"""LangfuseTracer against an in-memory exporter: no network, no Langfuse server."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from support_agent.config import Settings
from support_agent.contracts.model import Usage
from support_agent.observability.langfuse_tracer import LangfuseTracer, make_langfuse
from support_agent.observability.tracing import NoopTracer, build_tracer

EMAIL = "maya.okafor@example.com"
ADDRESS = "214 Alder Street"
CARD = "4242 4242 4242 4242"
RAW = (EMAIL, ADDRESS, "4242 4242", "ending in 4242")


@pytest.fixture(scope="session")
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture(scope="session")
def client(exporter: InMemorySpanExporter) -> Iterator[Langfuse]:
    settings = Settings(
        langfuse_public_key="pk-lf-test",
        langfuse_secret_key="sk-lf-test",  # pyright: ignore[reportArgumentType]
        langfuse_base_url="http://localhost:3999",
    )
    lf = make_langfuse(settings, span_exporter=exporter)
    yield lf
    lf.shutdown()


@pytest.fixture
def tracer(client: Langfuse, exporter: InMemorySpanExporter) -> LangfuseTracer:
    exporter.clear()
    return LangfuseTracer(client, base_url="http://localhost:3999/", project_id="proj-1")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def jl(value: Any) -> Any:
    return json.loads(str(value))


def finished(client: Langfuse, exporter: InMemorySpanExporter) -> list[ReadableSpan]:
    client.flush()
    return list(exporter.get_finished_spans())


def by_name(spans: list[ReadableSpan]) -> dict[str, ReadableSpan]:
    return {s.name: s for s in spans}


def run_turn(tracer: LangfuseTracer) -> str | None:
    with tracer.turn(conversation_id="conv-123", customer_id=7, input_text=f"I am {EMAIL}") as t:
        with tracer.span(name="route", kind="generation", model="model-x") as g:
            g.set_output(f"send to {ADDRESS}")
            g.set_usage(
                model="model-x",
                usage=Usage(
                    input_tokens=100,
                    output_tokens=20,
                    cache_read_input_tokens=50,
                    cache_creation_input_tokens=10,
                ),
                cost_usd=Decimal("0.0042"),
            )
        with tracer.span(
            name="lookup_order", kind="tool", input={"email": EMAIL, "order": "QM-100001"}
        ) as s:
            s.set_output({"ship_to": ADDRESS, "card": CARD})
        with tracer.span(name="search_help_center", kind="retriever", input="refund policy") as r:
            r.set_output([{"id": "KB-012", "text": "call us, card ending in 4242"}])
        with tracer.span(name="output_guard", kind="guardrail", input="reply") as gd:
            gd.set_output({"passed": True})
        t.set_output(f"Done for {EMAIL}")
        return t.trace_id


def test_span_tree_shape(
    tracer: LangfuseTracer, client: Langfuse, exporter: InMemorySpanExporter
) -> None:
    trace_id = run_turn(tracer)
    spans = finished(client, exporter)
    named = by_name(spans)
    assert set(named) == {
        "chat_turn",
        "route",
        "lookup_order",
        "search_help_center",
        "output_guard",
    }
    root = named["chat_turn"]
    assert root.parent is None
    assert root.context is not None
    for name in ("route", "lookup_order", "search_help_center", "output_guard"):
        child = named[name]
        assert child.parent is not None
        assert child.context is not None
        assert child.parent.span_id == root.context.span_id
        assert child.context.trace_id == root.context.trace_id
    assert trace_id == format(root.context.trace_id, "032x")


def test_attributes(
    tracer: LangfuseTracer, client: Langfuse, exporter: InMemorySpanExporter
) -> None:
    run_turn(tracer)
    named = by_name(finished(client, exporter))
    root = named["chat_turn"].attributes or {}
    assert root["langfuse.trace.name"] == "chat_turn"
    assert root["session.id"] == "conv-123"
    assert root["user.id"] == "7"
    for name in ("route", "lookup_order"):
        attrs = named[name].attributes or {}
        assert attrs["session.id"] == "conv-123"
    kinds = {
        n: (named[n].attributes or {})["langfuse.observation.type"]
        for n in ("route", "lookup_order", "search_help_center", "output_guard")
    }
    assert kinds == {
        "route": "generation",
        "lookup_order": "tool",
        "search_help_center": "retriever",
        "output_guard": "guardrail",
    }
    gen = named["route"].attributes or {}
    assert gen["langfuse.observation.model.name"] == "model-x"
    assert jl(gen["langfuse.observation.usage_details"]) == {
        "input": 100,
        "output": 20,
        "cache_read_input_tokens": 50,
        "cache_creation_input_tokens": 10,
    }
    assert jl(gen["langfuse.observation.cost_details"]) == {"total": 0.0042}


def test_every_string_attribute_is_redacted(
    tracer: LangfuseTracer, client: Langfuse, exporter: InMemorySpanExporter
) -> None:
    run_turn(tracer)
    spans = finished(client, exporter)
    checked = 0
    for span in spans:
        assert not any(raw in span.name for raw in RAW)
        for key, value in (span.attributes or {}).items():
            if isinstance(value, str):
                checked += 1
                assert not any(raw in value for raw in RAW), (span.name, key, value)
        for event in span.events:
            for value in (event.attributes or {}).values():
                assert not any(raw in str(value) for raw in RAW)
    assert checked > 10
    attrs = by_name(spans)["lookup_order"].attributes or {}
    payload = jl(attrs["langfuse.observation.input"])
    assert payload == {"email": "[EMAIL]", "order": "QM-100001"}
    out = jl((by_name(spans)["search_help_center"].attributes or {})["langfuse.observation.output"])
    assert out[0]["id"] == "KB-012"


def test_otel_mask_net_catches_unmasked_attributes(
    tracer: LangfuseTracer, client: Langfuse, exporter: InMemorySpanExporter
) -> None:
    """A raw OTel attribute that bypasses the `mask` hook is still scrubbed at export."""
    from opentelemetry import trace

    with tracer.turn(conversation_id="c", customer_id=None, input_text="hi"):
        trace.get_current_span().set_attribute("custom.note", f"mail {EMAIL} at {ADDRESS}")
    spans = finished(client, exporter)
    note = (by_name(spans)["chat_turn"].attributes or {})["custom.note"]
    assert EMAIL not in str(note)
    assert ADDRESS not in str(note)


def test_error_marks_span_without_leaking_message(
    tracer: LangfuseTracer, client: Langfuse, exporter: InMemorySpanExporter
) -> None:
    with (
        pytest.raises(ValueError),
        tracer.turn(conversation_id="c", customer_id=1, input_text="x"),
        tracer.span(name="boom", kind="tool"),
    ):
        raise ValueError(f"bad input from {EMAIL}")
    spans = finished(client, exporter)
    boom = by_name(spans)["boom"].attributes or {}
    assert boom["langfuse.observation.level"] == "ERROR"
    assert boom["langfuse.observation.status_message"] == "ValueError"
    for span in spans:
        assert all(EMAIL not in str(e.attributes) for e in span.events)


def test_customer_id_none_has_no_user(
    tracer: LangfuseTracer, client: Langfuse, exporter: InMemorySpanExporter
) -> None:
    with tracer.turn(conversation_id="c", customer_id=None, input_text="x"):
        pass
    attrs = by_name(finished(client, exporter))["chat_turn"].attributes or {}
    assert "user.id" not in attrs


def test_trace_url(client: Langfuse) -> None:
    t = LangfuseTracer(client, base_url="http://lf.example.com/", project_id="p1")
    assert t.trace_url("abc") == "http://lf.example.com/project/p1/traces/abc"
    assert t.trace_url(None) is None
    assert LangfuseTracer(client, base_url="http://x", project_id=None).trace_url("a") is None
    assert LangfuseTracer(client, base_url=None, project_id="p").trace_url("a") is None


def test_sdk_failures_never_reach_caller() -> None:
    class Broken:
        def start_as_current_observation(self, **_: Any) -> Any:
            raise RuntimeError("langfuse down")

        def flush(self) -> None:
            raise RuntimeError("flush failed")

        def shutdown(self) -> None:
            raise RuntimeError("shutdown failed")

    t = LangfuseTracer(Broken())  # type: ignore[arg-type]
    with t.turn(conversation_id="c", customer_id=1, input_text="x") as turn:
        with t.span(name="s", kind="tool") as s:
            s.set_output("o")
            s.set_usage(model="m", usage=Usage(), cost_usd=None)
            s.set_error("e")
        assert turn.trace_id is None
    t.flush()
    t.shutdown()


def test_caller_exceptions_propagate_unchanged() -> None:
    class Broken:
        def start_as_current_observation(self, **_: Any) -> Any:
            raise RuntimeError("langfuse down")

    t = LangfuseTracer(Broken())  # type: ignore[arg-type]
    with pytest.raises(KeyError), t.span(name="s", kind="tool"):
        raise KeyError("mine")


def test_build_tracer_noop_without_env() -> None:
    assert isinstance(build_tracer(Settings(_env_file=None)), NoopTracer)  # pyright: ignore[reportCallIssue]
    partial = Settings(_env_file=None, langfuse_public_key="pk")  # pyright: ignore[reportCallIssue]
    assert isinstance(build_tracer(partial), NoopTracer)


def test_build_tracer_returns_langfuse_when_configured(client: Langfuse) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        langfuse_public_key="pk-lf-test",
        langfuse_secret_key="sk-lf-test",  # pyright: ignore[reportArgumentType]
        langfuse_base_url="http://localhost:3999",
        langfuse_project_id="proj",
    )
    tracer = build_tracer(settings)
    assert isinstance(tracer, LangfuseTracer)
    assert tracer.trace_url("t1") == "http://localhost:3999/project/proj/traces/t1"


def test_build_tracer_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import support_agent.observability.langfuse_tracer as mod

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("init failed")

    monkeypatch.setattr(mod, "make_langfuse", boom)
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        langfuse_public_key="pk",
        langfuse_secret_key="sk",  # pyright: ignore[reportArgumentType]
        langfuse_base_url="http://localhost:1",
    )
    assert isinstance(build_tracer(settings), NoopTracer)
