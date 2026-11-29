"""`ChatModel` implementations: the Anthropic Messages API, and a scripted fake for tests."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from typing import Any

import anthropic
from pydantic import Field

from support_agent.contracts.model import (
    ContentBlock,
    ModelCall,
    ModelError,
    ModelResponse,
    TextCallback,
    Usage,
)


def _usage(raw: Any) -> Usage:
    return Usage(
        input_tokens=getattr(raw, "input_tokens", 0) or 0,
        output_tokens=getattr(raw, "output_tokens", 0) or 0,
        cache_read_input_tokens=getattr(raw, "cache_read_input_tokens", 0) or 0,
        cache_creation_input_tokens=getattr(raw, "cache_creation_input_tokens", 0) or 0,
    )


class ResolveCall(ModelCall):
    """A `ModelCall` with the `tool_choice` knob the contract lacks (see docs/requests/agent.md).

    The step-cap final call sends `{"type": "none"}`: tools stay in the request (the cached
    prefix and preserved-thinking binding need an unchanged tool list) but cannot be called.
    Drop this subclass once `ModelCall.tool_choice` exists in the contract."""

    tool_choice: dict[str, Any] | None = Field(default=None)


class AnthropicChatModel:
    """Streams every call so text deltas reach the UI as they arrive.

    The SDK's own OpenTelemetry spans are disabled: our tracing owns the generation span and
    its token usage (see docs/research/anthropic-sdk.md section 10)."""

    def __init__(
        self, *, api_key: str | None, timeout_seconds: float, max_retries: int = 2
    ) -> None:
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            timeout=timeout_seconds,
            max_retries=max_retries,
            open_telemetry=False,
        )

    async def complete(self, call: ModelCall, on_text: TextCallback | None = None) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "model": call.model,
            "max_tokens": call.max_tokens,
            "system": [
                {"type": "text", "text": call.system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": call.messages,
        }
        if call.tools:
            kwargs["tools"] = call.tools
            tool_choice = getattr(call, "tool_choice", None)
            if tool_choice:
                kwargs["tool_choice"] = tool_choice
        output_config: dict[str, Any] = {}
        if call.effort:
            output_config["effort"] = call.effort
        if call.output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": call.output_schema}
        if output_config:
            kwargs["output_config"] = output_config

        t0 = time.perf_counter()
        try:
            async with self._client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if event.type == "text" and on_text is not None:
                        await on_text(event.text)
                final = await stream.get_final_message()
        except (
            anthropic.RateLimitError,
            anthropic.InternalServerError,
            anthropic.APITimeoutError,
            anthropic.APIConnectionError,
        ) as exc:
            raise ModelError(f"{type(exc).__name__}: {exc}", retryable=True) from exc
        except anthropic.APIError as exc:
            raise ModelError(f"{type(exc).__name__}: {exc}", retryable=False) from exc

        content: list[ContentBlock] = [
            b.model_dump(mode="json", exclude_none=True) for b in final.content
        ]
        return ModelResponse(
            model=final.model,
            content=content,
            stop_reason=final.stop_reason,
            usage=_usage(final.usage),
            latency_ms=(time.perf_counter() - t0) * 1000,
        )


# --- fake --------------------------------------------------------------------

Script = Callable[[ModelCall], list[ContentBlock] | ModelResponse]


def text_block(text: str) -> ContentBlock:
    return {"type": "text", "text": text}


def tool_use_block(tool_use_id: str, name: str, arguments: dict[str, Any]) -> ContentBlock:
    return {"type": "tool_use", "id": tool_use_id, "name": name, "input": arguments}


class FakeChatModel:
    """Deterministic stand-in for tests. Give it either a list of canned replies (consumed in
    order, per purpose) or a function of the call. Records every call for assertions."""

    def __init__(
        self,
        replies: dict[str, Sequence[list[ContentBlock]]] | None = None,
        *,
        script: Script | None = None,
        chunk_size: int = 12,
    ) -> None:
        self._replies = {k: list(v) for k, v in (replies or {}).items()}
        self._script = script
        self._chunk = chunk_size
        self.calls: list[ModelCall] = []

    async def complete(self, call: ModelCall, on_text: TextCallback | None = None) -> ModelResponse:
        self.calls.append(call.model_copy(deep=True))
        if self._script is not None:
            produced = self._script(call)
        else:
            queue = self._replies.get(call.purpose)
            if not queue:
                raise AssertionError(f"FakeChatModel has no reply left for purpose={call.purpose}")
            produced = queue.pop(0)
        if isinstance(produced, ModelResponse):
            response = produced
        else:
            has_tool = any(b.get("type") == "tool_use" for b in produced)
            if call.output_schema is not None and not has_tool:
                # Structured output: the fake returns JSON text, validate it parses.
                json.loads("".join(b.get("text", "") for b in produced))
            response = ModelResponse(
                model=call.model,
                content=produced,
                stop_reason="tool_use" if has_tool else "end_turn",
                usage=Usage(input_tokens=100, output_tokens=20),
                latency_ms=1.0,
            )
        if on_text is not None:
            for block in response.content:
                if block.get("type") == "text":
                    text = block["text"]
                    for i in range(0, len(text), self._chunk):
                        await on_text(text[i : i + self._chunk])
        return response
