"""Tracing seam. Callers pass raw data; implementations redact PII (emails, street addresses,
payment fragments) before anything leaves the process. `NoopTracer` is used when Langfuse is not
configured, so tracing never affects behavior."""

from __future__ import annotations

from contextlib import AbstractContextManager
from decimal import Decimal
from typing import Any, Literal, Protocol

from support_agent.contracts.model import Usage

SpanKind = Literal["generation", "tool", "retriever", "guardrail", "span"]


class SpanHandle(Protocol):
    def set_output(self, output: Any) -> None: ...

    def set_usage(self, *, model: str, usage: Usage, cost_usd: Decimal | None) -> None: ...

    def set_error(self, message: str) -> None: ...


class TurnSpanHandle(SpanHandle, Protocol):
    @property
    def trace_id(self) -> str | None:
        """32-hex trace id, or None when tracing is disabled."""
        ...


class Tracer(Protocol):
    def turn(
        self, *, conversation_id: str, customer_id: int | None, input_text: str
    ) -> AbstractContextManager[TurnSpanHandle]:
        """Root span for one customer turn; groups traces by conversation (session id)."""
        ...

    def span(
        self, *, name: str, kind: SpanKind, input: Any = None, model: str | None = None
    ) -> AbstractContextManager[SpanHandle]:
        """Child span of the current turn."""
        ...

    def trace_url(self, trace_id: str | None) -> str | None: ...

    def flush(self) -> None: ...
