"""Tracer implementations. Skeleton: `NoopTracer` only; the tracing track adds Langfuse."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

from support_agent.config import Settings
from support_agent.contracts.model import Usage
from support_agent.contracts.tracing import SpanKind, Tracer


class _NoopSpan:
    trace_id: str | None = None

    def set_output(self, output: Any) -> None:
        return None

    def set_usage(self, *, model: str, usage: Usage, cost_usd: Decimal | None) -> None:
        return None

    def set_error(self, message: str) -> None:
        return None


class NoopTracer:
    @contextmanager
    def turn(
        self, *, conversation_id: str, customer_id: int | None, input_text: str
    ) -> Iterator[_NoopSpan]:
        yield _NoopSpan()

    @contextmanager
    def span(
        self, *, name: str, kind: SpanKind, input: Any = None, model: str | None = None
    ) -> Iterator[_NoopSpan]:
        yield _NoopSpan()

    def trace_url(self, trace_id: str | None) -> str | None:
        return None

    def flush(self) -> None:
        return None


def build_tracer(settings: Settings) -> Tracer:
    """Langfuse when LANGFUSE_* are set, otherwise a no-op."""
    return NoopTracer()
