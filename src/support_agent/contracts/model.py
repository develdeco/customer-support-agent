"""The chat-model seam. Production uses the Anthropic Messages API; tests use a fake.

Messages and content blocks are Anthropic wire-format dicts (`{"role": ..., "content": [...]}`)
so assistant content, including thinking blocks, can be stored and replayed unchanged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

ContentBlock = dict[str, Any]
MessageParam = dict[str, Any]
ToolDefinition = dict[str, Any]

TextCallback = Callable[[str], Awaitable[None]]


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            cache_creation_input_tokens=(
                self.cache_creation_input_tokens + other.cache_creation_input_tokens
            ),
        )


class ModelCall(BaseModel):
    """One request to a chat model."""

    purpose: Literal["route", "resolve", "summarize", "judge", "simulate"]
    model: str
    system: str
    messages: list[MessageParam]
    tools: list[ToolDefinition] = Field(default_factory=list)
    max_tokens: int = 4096
    tool_choice: dict[str, Any] | None = Field(
        default=None, description='e.g. {"type": "none"}; forced any/tool is a 400 on Opus 5.5'
    )
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    output_schema: dict[str, Any] | None = Field(
        default=None, description="JSON schema for structured output (no tools allowed with it)"
    )


class ModelResponse(BaseModel):
    model: str
    content: list[ContentBlock] = Field(description="Assistant content blocks, replay unchanged")
    stop_reason: str | None
    usage: Usage
    latency_ms: float
    request_id: str | None = None

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    @property
    def tool_uses(self) -> list[ContentBlock]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class ModelError(Exception):
    """Raised by ChatModel implementations after their own retries are exhausted."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class ChatModel(Protocol):
    async def complete(self, call: ModelCall, on_text: TextCallback | None = None) -> ModelResponse:
        """Run one model call. If `on_text` is given, text deltas are streamed to it."""
        ...
