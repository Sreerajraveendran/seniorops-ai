"""Provider-agnostic agent loop with tool use, emitting events for streaming UIs."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent.persona import SYSTEM_PROMPT
from app.llm.base import LLMError, LLMProvider, LLMResponse
from app.memory.store import SessionStore
from app.observability import AGENT_TURNS, LLM_ERRORS, LLM_LATENCY, LLM_TOKENS
from app.tools.registry import ToolContext, ToolExecutor

log = logging.getLogger("seniorops.agent")

# Returns prior turns as (role, text) pairs, oldest first; role is "user" or "assistant".
HistoryRebuilder = Callable[[], Awaitable[list[tuple[str, str]]]]


@dataclass
class TurnResult:
    reply: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    iterations: int = 0
    latency_s: float = 0.0
    stop_reason: str = ""
    error: str = ""


class Agent:
    def __init__(
        self,
        llm: LLMProvider,
        executor: ToolExecutor,
        sessions: SessionStore,
        max_iterations: int = 8,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        self.llm = llm
        self.executor = executor
        self.sessions = sessions
        self.max_iterations = max_iterations
        self.system_prompt = system_prompt

    async def _history(self, session_id: str, rebuild: HistoryRebuilder | None) -> list[dict[str, Any]]:
        history = await self.sessions.load(session_id, self.llm.name, self.llm.model)
        if history or rebuild is None:
            return history
        # Cache miss (expired, Redis restarted, or model switched): rebuild from the durable transcript.
        return [
            self.llm.user_message(text) if role == "user" else self.llm.assistant_text_message(text)
            for role, text in await rebuild()
        ]

    def _call_streaming(self, history: list[dict[str, Any]]) -> _StreamingCall:
        return _StreamingCall(self.llm, self.system_prompt, history, self.executor.specs)

    async def stream(
        self,
        session_id: str,
        message: str,
        ctx: ToolContext,
        rebuild: HistoryRebuilder | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yields events: tool_call, tool_result, message, error, done(TurnResult)."""
        started = time.perf_counter()
        result = TurnResult()
        history = await self._history(session_id, rebuild)
        history.append(self.llm.user_message(message))

        try:
            for iteration in range(1, self.max_iterations + 1):
                result.iterations = iteration
                t0 = time.perf_counter()
                call = self._call_streaming(history)
                try:
                    async for chunk in call:
                        yield {"type": "delta", "text": chunk}
                except LLMError:
                    LLM_ERRORS.labels(self.llm.name).inc()
                    raise
                resp = call.response
                if resp is None:  # iteration always sets it or raises; guard for type checkers
                    raise LLMError("The model returned no response.")
                LLM_LATENCY.labels(self.llm.name, self.llm.model).observe(time.perf_counter() - t0)
                LLM_TOKENS.labels(self.llm.name, self.llm.model, "input").inc(resp.input_tokens)
                LLM_TOKENS.labels(self.llm.name, self.llm.model, "output").inc(resp.output_tokens)
                LLM_TOKENS.labels(self.llm.name, self.llm.model, "cache_read").inc(resp.cache_read_tokens)
                result.input_tokens += resp.input_tokens
                result.output_tokens += resp.output_tokens
                result.cache_read_tokens += resp.cache_read_tokens
                result.stop_reason = resp.stop_reason
                history.append(resp.assistant_message)

                if resp.text and resp.tool_calls:
                    yield {"type": "thinking_aloud", "text": resp.text}

                if not resp.tool_calls:
                    result.reply = resp.text
                    if resp.stop_reason == "max_tokens":
                        result.reply += "\n\n_[Response truncated at the token limit - ask me to continue.]_"
                    yield {"type": "message", "text": result.reply}
                    break

                for call in resp.tool_calls:
                    yield {"type": "tool_call", "id": call.id, "name": call.name, "arguments": call.arguments}
                # Independent tool calls run concurrently; results go back together.
                results = await asyncio.gather(*(self.executor.execute(c, ctx) for c in resp.tool_calls))
                for call, res in zip(resp.tool_calls, results, strict=True):
                    result.tool_calls.append(
                        {"name": call.name, "arguments": call.arguments, "is_error": res.is_error}
                    )
                    yield {
                        "type": "tool_result",
                        "id": res.call_id,
                        "name": res.name,
                        "is_error": res.is_error,
                        "preview": res.content[:800],
                    }
                history.extend(self.llm.tool_result_messages(list(results)))
            else:
                result.reply = (
                    "I hit my tool-call limit for this turn before reaching a confident answer. "
                    "Here's where I got to - ask me to continue or narrow the question."
                )
                result.stop_reason = "max_iterations"
                yield {"type": "message", "text": result.reply}

            await self.sessions.save(session_id, self.llm.name, self.llm.model, history)
            AGENT_TURNS.labels(result.stop_reason or "end").inc()
        except LLMError as e:
            result.error = str(e)
            AGENT_TURNS.labels("llm_error").inc()
            yield {"type": "error", "message": str(e)}
        except Exception:
            log.exception("agent turn failed", extra={"session_id": session_id})
            result.error = "Internal error while processing the request."
            AGENT_TURNS.labels("internal_error").inc()
            yield {"type": "error", "message": result.error}

        result.latency_s = time.perf_counter() - started
        yield {"type": "done", "result": result}

    async def run(
        self, session_id: str, message: str, ctx: ToolContext, rebuild: HistoryRebuilder | None = None
    ) -> TurnResult:
        final = TurnResult()
        async for event in self.stream(session_id, message, ctx, rebuild):
            if event["type"] == "done":
                final = event["result"]
        return final


class _StreamingCall:
    """Runs one model call in the background and yields its text chunks as they arrive.

    Iterate it to receive chunks; afterwards `.response` holds the LLMResponse. If the call fails,
    iteration raises its exception (e.g. LLMError).
    """

    def __init__(
        self, llm: LLMProvider, system: str, history: list[dict[str, Any]], tools: list[Any]
    ) -> None:
        self._args = (system, history, tools)
        self._llm = llm
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self.response: LLMResponse | None = None

    async def _on_text(self, chunk: str) -> None:
        self._queue.put_nowait(chunk)

    def __aiter__(self) -> AsyncIterator[str]:
        return self._run()

    async def _run(self) -> AsyncIterator[str]:
        task = asyncio.create_task(self._llm.complete(*self._args, on_text=self._on_text))
        try:
            while True:
                getter = asyncio.ensure_future(self._queue.get())
                done, _ = await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    yield getter.result()
                    continue
                getter.cancel()
                break
            while not self._queue.empty():  # chunks that arrived just before the call finished
                yield self._queue.get_nowait()
            self.response = task.result()  # re-raises the call's exception
        finally:
            if not task.done():  # consumer stopped early (e.g. client disconnected)
                task.cancel()
