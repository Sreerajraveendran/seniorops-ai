"""OpenAI-compatible provider: OpenAI, Gemini, Groq, Ollama, vLLM, Azure/LiteLLM gateways."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import openai

from app.llm.base import LLMError, LLMProvider, LLMResponse, TextCallback, ToolCall, ToolResult, ToolSpec

# Providers known to accept stream_options.include_usage (token counts on the final chunk).
_USAGE_IN_STREAM = {"openai", "groq", "deepseek"}


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self, name: str, api_key: str, model: str, base_url: str, max_tokens: int, timeout: float
    ) -> None:
        self.name = name
        self.client = openai.AsyncOpenAI(
            api_key=api_key or "not-needed", base_url=base_url or None, timeout=timeout, max_retries=3
        )
        self.model = model
        self.max_tokens = max_tokens

    def user_message(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def tool_result_messages(self, results: list[ToolResult]) -> list[dict[str, Any]]:
        return [
            {
                "role": "tool",
                "tool_call_id": r.call_id,
                "content": ("ERROR: " if r.is_error else "") + r.content,
            }
            for r in results
        ]

    async def complete(
        self,
        system: str,
        history: list[dict[str, Any]],
        tools: list[ToolSpec],
        on_text: TextCallback | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *history],
            "stream": True,
        }
        if self.name in _USAGE_IN_STREAM:
            kwargs["stream_options"] = {"include_usage": True}
        if tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ]
        if self.name == "openai":
            kwargs["max_completion_tokens"] = self.max_tokens
        else:
            kwargs["max_tokens"] = self.max_tokens

        text_parts: list[str] = []
        partial_calls: dict[int, dict[str, str]] = {}  # tool calls arrive in fragments, keyed by index
        finish_reason = ""
        model = self.model
        usage: Any = None
        try:
            stream = await self.client.chat.completions.create(**kwargs)
            async for chunk in stream:
                model = chunk.model or model
                usage = chunk.usage or _groq_usage(chunk) or usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish_reason = choice.finish_reason or finish_reason
                delta = choice.delta
                if delta is None:
                    continue
                if delta.content:
                    text_parts.append(delta.content)
                    if on_text:
                        await on_text(delta.content)
                for tc in delta.tool_calls or []:
                    slot = partial_calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
        except openai.RateLimitError as e:
            raise LLMError("LLM rate limit reached, please retry shortly.") from e
        except openai.AuthenticationError as e:
            raise LLMError("LLM authentication failed - check your API key in .env.") from e
        except openai.BadRequestError as e:
            raise LLMError(f"LLM rejected the request: {e.message}") from e
        except openai.APIStatusError as e:
            raise LLMError(f"LLM provider error ({e.status_code}).") from e
        except openai.APIConnectionError as e:
            raise LLMError("Could not reach the LLM provider.") from e

        text = "".join(text_parts)
        calls: list[ToolCall] = []
        native_calls: list[dict[str, Any]] = []
        for _, slot in sorted(partial_calls.items()):
            if not slot["name"]:
                continue
            try:
                args = json.loads(slot["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": slot["arguments"]}
            calls.append(ToolCall(id=slot["id"], name=slot["name"], arguments=args))
            native_calls.append(
                {
                    "id": slot["id"],
                    "type": "function",
                    "function": {"name": slot["name"], "arguments": slot["arguments"]},
                }
            )

        assistant: dict[str, Any] = {"role": "assistant", "content": text}
        if native_calls:
            assistant["tool_calls"] = native_calls

        stop_map = {"stop": "end", "tool_calls": "tool_use", "length": "max_tokens"}
        stop = stop_map.get(finish_reason, finish_reason)
        if calls:
            stop = "tool_use"
        cached = 0
        if usage is not None and getattr(usage, "prompt_tokens_details", None):
            cached = getattr(usage.prompt_tokens_details, "cached_tokens", 0) or 0
        return LLMResponse(
            text=text,
            tool_calls=calls,
            stop_reason=stop,
            assistant_message=assistant,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            cache_read_tokens=cached,
            model=model,
        )


def _groq_usage(chunk: Any) -> Any:
    """Groq also reports usage on the final chunk under `x_groq.usage`."""
    extra = getattr(chunk, "x_groq", None) or (getattr(chunk, "model_extra", None) or {}).get("x_groq")
    if isinstance(extra, dict):
        u = extra.get("usage")
        return SimpleNamespace(**u) if isinstance(u, dict) else None
    return getattr(extra, "usage", None)
