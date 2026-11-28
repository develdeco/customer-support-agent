"""Langfuse implementation of the `Tracer` contract (Langfuse SDK 5.x on OpenTelemetry).

Safety properties:
- every input, output and attribute is redacted: structured data through the SDK `mask` hook,
  every string span attribute again through `mask_otel_spans` (fails closed);
- span events are NOT maskable by the SDK, so no code path here puts user text in an event
  (errors are reported as a type name, never `record_exception`);
- no Langfuse failure (bad keys, network down, SDK bug) reaches the caller: every SDK call is
  wrapped, and the export runs on a background thread;
- `trace_url` is built from configuration, never from a blocking API call.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from typing import Any

from langfuse import Langfuse, propagate_attributes
from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

from support_agent.config import Settings
from support_agent.contracts.model import Usage
from support_agent.contracts.tracing import SpanKind
from support_agent.observability.redact import redact, redact_obj

log = logging.getLogger(__name__)

TRACE_NAME = "chat_turn"
TRACE_TAGS = ["support-agent"]


def _mask(*, data: Any, **_: Any) -> Any:
    return redact_obj(data)


def _mask_otel_spans(*, params: Any) -> MaskOtelSpansResult | None:
    """Safety net: redact every string attribute of every span just before export."""
    try:
        patches: dict[Any, OtelSpanPatch] = {}
        for ident, span in params.spans.items():
            changed = {
                key: new
                for key, value in span.attributes.items()
                if isinstance(value, str) and (new := redact(value)) != value
            }
            if changed:
                patches[ident] = OtelSpanPatch(set_attributes=changed)
        return MaskOtelSpansResult(span_patches=patches)
    except Exception:
        log.warning("span masking failed; dropping attributes of the batch")
        return MaskOtelSpansResult(
            span_patches={
                ident: OtelSpanPatch(delete_attributes=tuple(span.attributes))
                for ident, span in params.spans.items()
            }
        )


def make_langfuse(settings: Settings, **overrides: Any) -> Langfuse:
    """Build the SDK client with redaction hooks. `overrides` is the test seam (span_exporter)."""
    secret = (
        settings.langfuse_secret_key.get_secret_value() if settings.langfuse_secret_key else None
    )
    kwargs: dict[str, Any] = {
        "public_key": settings.langfuse_public_key,
        "secret_key": secret,
        "base_url": settings.langfuse_base_url,
        "mask": _mask,
        "mask_otel_spans": _mask_otel_spans,
    }
    kwargs.update(overrides)
    return Langfuse(**kwargs)


def _safe(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception:
        log.debug("langfuse call failed", exc_info=True)


class _Handle:
    """Span handle. Every method swallows SDK errors."""

    def __init__(self, obs: Any = None) -> None:
        self._obs = obs

    @property
    def trace_id(self) -> str | None:
        try:
            return getattr(self._obs, "trace_id", None)
        except Exception:
            return None

    def set_output(self, output: Any) -> None:
        if self._obs is not None:
            _safe(lambda: self._obs.update(output=output))

    def set_usage(self, *, model: str, usage: Usage, cost_usd: Decimal | None) -> None:
        if self._obs is None:
            return
        details: dict[str, int] = {
            "input": usage.input_tokens,
            "output": usage.output_tokens,
        }
        if usage.cache_read_input_tokens:
            details["cache_read_input_tokens"] = usage.cache_read_input_tokens
        if usage.cache_creation_input_tokens:
            details["cache_creation_input_tokens"] = usage.cache_creation_input_tokens
        cost = {"total": float(cost_usd)} if cost_usd is not None else None
        _safe(lambda: self._obs.update(model=model, usage_details=details, cost_details=cost))

    def set_error(self, message: str) -> None:
        if self._obs is not None:
            _safe(lambda: self._obs.update(level="ERROR", status_message=redact(message)))


class LangfuseTracer:
    def __init__(
        self,
        client: Langfuse,
        *,
        base_url: str | None = None,
        project_id: str | None = None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/") if base_url else None
        self._project_id = project_id

    @contextmanager
    def turn(
        self, *, conversation_id: str, customer_id: int | None, input_text: str
    ) -> Iterator[_Handle]:
        with self._observe(
            name=TRACE_NAME,
            as_type="span",
            input=input_text,
            propagate={
                "session_id": conversation_id,
                "user_id": str(customer_id) if customer_id is not None else None,
                "trace_name": TRACE_NAME,
                "tags": TRACE_TAGS,
            },
        ) as handle:
            yield handle

    @contextmanager
    def span(
        self, *, name: str, kind: SpanKind, input: Any = None, model: str | None = None
    ) -> Iterator[_Handle]:
        extra: dict[str, Any] = {"model": model} if kind == "generation" and model else {}
        with self._observe(name=redact(name), as_type=kind, input=input, **extra) as handle:
            yield handle

    @contextmanager
    def _observe(
        self, *, propagate: dict[str, Any] | None = None, **kwargs: Any
    ) -> Iterator[_Handle]:
        stack = ExitStack()
        handle = _Handle()
        try:
            obs = stack.enter_context(self._client.start_as_current_observation(**kwargs))
            if propagate:
                stack.enter_context(propagate_attributes(**propagate))
            handle = _Handle(obs)
        except Exception:
            log.debug("langfuse span start failed", exc_info=True)
            _safe(stack.close)
            stack = ExitStack()
        error: Exception | None = None
        try:
            yield handle
        except Exception as exc:
            # Handled here so the SDK/OTel never records the exception (its message would land
            # in an unmasked span event); only the type name is reported.
            error = exc
            handle.set_error(type(exc).__name__)
        finally:
            _safe(stack.close)
        if error is not None:
            raise error

    def trace_url(self, trace_id: str | None) -> str | None:
        if not trace_id or not self._base_url or not self._project_id:
            return None
        return f"{self._base_url}/project/{self._project_id}/traces/{trace_id}"

    def flush(self) -> None:
        _safe(self._client.flush)

    def shutdown(self) -> None:
        _safe(self._client.shutdown)
