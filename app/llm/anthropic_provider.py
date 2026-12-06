"""Anthropic Claude provider (official `anthropic` SDK)."""

from __future__ import annotations

from typing import Any

import anthropic

from app.llm.base import LLMError, LLMProvider, LLMResponse, TextCallback, ToolCall, ToolResult, ToolSpec

# Models that support server-side refusal fallbacks ("fallbacks": "default").
_FALLBACK_PREFIXES = ("claude-opus-5", "claude-fable-5", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that take output_config.effort with adaptive thinking.
_NO_EFFORT_PREFIXES = ("claude-haiku-4", "claude-sonnet-4-5", "claude-3")


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, api_key: str, model: str, max_tokens: int, effort: str, timeout: float) -> None:
        self.client = anthropic.AsyncAnthropic(api_key=api_key or None, timeout=timeout, max_retries=3)
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.use_fallbacks = model.startswith(_FALLBACK_PREFIXES)
        self.use_effort = not model.startswith(_NO_EFFORT_PREFIXES)

    def user_message(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def tool_result_messages(self, results: list[ToolResult]) -> list[dict[str, Any]]:
        # All results of one turn go in ONE user message (keeps parallel tool use working).
        return [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": r.call_id,
                        "content": r.content,
                        "is_error": r.is_error,
                    }
                    for r in results
                ],
            }
        ]

    async def complete(
        self,
        system: str,
        history: list[dict[str, Any]],
        tools: list[ToolSpec],
        on_text: TextCallback | None = None,
    ) -> LLMResponse:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": history,
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ],
            # Auto prompt caching: system prompt + tools + prior turns are a stable prefix.
            "cache_control": {"type": "ephemeral"},
        }
        if self.use_effort:
            params["thinking"] = {"type": "adaptive"}
            params["output_config"] = {"effort": self.effort}

        try:
            if self.use_fallbacks:
                # Long outputs -> stream and collect the final message to avoid HTTP timeouts.
                async with self.client.beta.messages.stream(
                    betas=[_FALLBACK_BETA], fallbacks="default", **params
                ) as stream:
                    msg = await _consume(stream, on_text)
            else:
                async with self.client.messages.stream(**params) as stream:
                    msg = await _consume(stream, on_text)
        except anthropic.RateLimitError as e:
            raise LLMError("LLM rate limit reached, please retry shortly.") from e
        except anthropic.AuthenticationError as e:
            raise LLMError("LLM authentication failed - check your API key in .env.") from e
        except anthropic.BadRequestError as e:
            raise LLMError(f"LLM rejected the request: {e.message}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"LLM provider error ({e.status_code}).") from e
        except anthropic.APIConnectionError as e:
            raise LLMError("Could not reach the LLM provider.") from e

        text = "".join(b.text for b in msg.content if b.type == "text")
        calls = [
            ToolCall(id=b.id, name=b.name, arguments=dict(b.input or {}))
            for b in msg.content
            if b.type == "tool_use"
        ]
        stop = {"end_turn": "end", "tool_use": "tool_use"}.get(msg.stop_reason or "", msg.stop_reason or "")
        if stop == "refusal":
            text = text or "I can't help with that request."
        usage = msg.usage
        return LLMResponse(
            text=text,
            tool_calls=calls,
            stop_reason=stop,
            # Pass every block back unchanged (thinking blocks included).
            assistant_message={
                "role": "assistant",
                "content": [b.model_dump(exclude_none=True) for b in msg.content],
            },
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            model=msg.model,
        )


async def _consume(stream: Any, on_text: TextCallback | None) -> Any:
    """Forward answer text as it arrives (thinking is not shown), then return the final message."""
    if on_text:
        async for text in stream.text_stream:
            await on_text(text)
    return await stream.get_final_message()
