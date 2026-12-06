"""Provider-neutral LLM interface.

Each provider keeps conversation history in its *native* message format (so provider-specific
state such as Claude thinking blocks is passed back unchanged), while the agent loop only
deals with the neutral types below.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

# Receives each chunk of answer text as the model generates it (for streaming UIs).
TextCallback = Callable[[str], Awaitable[None]]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema (object)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str  # "end" | "tool_use" | "max_tokens" | "refusal" | provider-specific
    assistant_message: dict[str, Any]  # native message to append to history
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    model: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class LLMError(RuntimeError):
    """Raised for provider failures the caller should surface to the user."""


class LLMProvider(ABC):
    name: str = "base"
    model: str = ""

    @abstractmethod
    def user_message(self, text: str) -> dict[str, Any]:
        """Native representation of a user text turn."""

    def assistant_text_message(self, text: str) -> dict[str, Any]:
        """Native representation of a plain-text assistant turn (used to rebuild history)."""
        return {"role": "assistant", "content": text}

    @abstractmethod
    def tool_result_messages(self, results: list[ToolResult]) -> list[dict[str, Any]]:
        """Native message(s) carrying all tool results of one assistant turn."""

    @abstractmethod
    async def complete(
        self,
        system: str,
        history: list[dict[str, Any]],
        tools: list[ToolSpec],
        on_text: TextCallback | None = None,
    ) -> LLMResponse:
        """Run one model call. If on_text is given, answer text is passed to it as it streams."""
