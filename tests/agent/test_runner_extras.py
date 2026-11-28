"""Citations, action proposals, cost, tracing, session-note format and prompt sanity."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest

from support_agent.agent import notes, prompts
from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.agent.runner import validate_citations
from support_agent.contracts.agent import ActionProposed
from support_agent.contracts.model import Usage
from support_agent.contracts.tools import (
    RetrievalRecord,
    ToolContext,
    ToolName,
    ToolResult,
    ToolStatus,
)
from support_agent.contracts.tracing import SpanKind
from tests.agent.fakes import (
    Harness,
    ScriptedExecutor,
    done,
    kinds,
    propose,
    route_json,
    search_result,
)


def two_step(final_text: str, intent: str = "policy_question") -> FakeChatModel:
    return FakeChatModel(
        {
            "route": [route_json(intent)],
            "resolve": [
                [tool_use_block("t1", "search_help_center", {"query": "x"})],
                [text_block(final_text)],
            ],
        }
    )


def search_exec() -> ScriptedExecutor:
    def search(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return search_result("KB-007", "KB-012")

    return ScriptedExecutor({"search_help_center": search})


async def test_unknown_citation_is_stripped_reported_and_not_listed() -> None:
    h = Harness(
        two_step("Returns take 30 days [KB-007]. Also see [KB-999] for more."), search_exec()
    )
    final = done(await h.turn("returns?"))

    assert final.text == "Returns take 30 days [KB-007]. Also see for more."
    assert [c.article_id for c in final.citations] == ["KB-007"]
    assert final.guard_violations == ["citation:KB-999"]
    assert h.store.turns[0].assistant_text == final.text


async def test_citations_accept_articles_retrieved_in_earlier_turns() -> None:
    model = FakeChatModel(
        {
            "route": [route_json(), route_json()],
            "resolve": [
                [tool_use_block("t1", "search_help_center", {"query": "x"})],
                [text_block("First answer [KB-012].")],
                [text_block("As I said, see [KB-012] again.")],
            ],
        }
    )
    h = Harness(model, search_exec())
    await h.turn("first")
    second = done(await h.turn("second"))
    assert [c.article_id for c in second.citations] == ["KB-012"]
    assert second.guard_violations == []


def test_irrelevant_retrieval_does_not_license_a_citation() -> None:
    record = RetrievalRecord(
        tool_use_id="t",
        query="q",
        relevant=False,
        results=[{"article_id": "KB-020", "title": "T", "slug": "t"}],
    )
    text, citations, unverified = validate_citations("See [KB-020].", [record], [])
    assert text == "See." and citations == [] and unverified == ["KB-020"]


async def test_action_proposed_event_for_newly_proposed_actions_only() -> None:
    def refund(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        ctx.state.pending_actions.append(
            propose("act-1", ToolName.ISSUE_REFUND, "Refund 49.00 USD for QM-100004")
        )
        return ToolResult(status=ToolStatus.NEEDS_CONFIRMATION, message="Ask the customer.")

    model = FakeChatModel(
        {
            "route": [route_json("order_action")],
            "resolve": [
                [tool_use_block("t1", "issue_refund", {"order_number": "QM-100004"})],
                [text_block("Shall I refund 49.00 USD for QM-100004?")],
            ],
        }
    )
    h = Harness(model, ScriptedExecutor({"issue_refund": refund}))
    events = await h.turn("refund the skillet")

    proposed = [e for e in events if isinstance(e, ActionProposed)]
    assert [(p.action_id, p.tool) for p in proposed] == [("act-1", "issue_refund")]
    assert kinds(events)[-2:] == ["action_proposed", "done"]
    # The pending action now sits in the session state, so the next turn's note mentions it.
    assert h.store.state.pending_actions[0].id == "act-1"


async def test_cost_comes_from_the_pricing_file() -> None:
    model = FakeChatModel({"route": [route_json()], "resolve": [[text_block("Hello!")]]})
    final = done(await Harness(model).turn("hi"))

    # FakeChatModel reports 100 input and 20 output tokens per call.
    haiku = Decimal("100") * Decimal("0.10") + Decimal("20") * Decimal("0.50")
    opus = Decimal("100") * Decimal("4.00") + Decimal("20") * Decimal("20.00")
    assert final.cost_usd == ((haiku + opus) / Decimal(1_000_000)).quantize(Decimal("0.000001"))
    assert set(final.usage_by_model) == {"claude-haiku-5-5", "claude-opus-5-5"}


async def test_unpriced_model_gives_unknown_cost() -> None:
    model = FakeChatModel({"route": [route_json()], "resolve": [[text_block("Hello!")]]})
    final = done(await Harness(model, router_model="mystery-model").turn("hi"))
    assert final.cost_usd is None


class RecordingTracer:
    """Tracer that records spans in order; behavior must not depend on it."""

    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []

    @contextmanager
    def turn(
        self, *, conversation_id: str, customer_id: int | None, input_text: str
    ) -> Iterator[Any]:
        yield _Span({})

    @contextmanager
    def span(
        self, *, name: str, kind: SpanKind, input: Any = None, model: str | None = None
    ) -> Iterator[Any]:
        record: dict[str, Any] = {"name": name, "kind": kind, "input": input, "model": model}
        self.spans.append(record)
        yield _Span(record)

    def trace_url(self, trace_id: str | None) -> str | None:
        return None

    def flush(self) -> None:
        return None


class _Span:
    trace_id = "a" * 32

    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record

    def set_output(self, output: Any) -> None:
        self.record["output"] = output

    def set_usage(self, *, model: str, usage: Usage, cost_usd: Decimal | None) -> None:
        self.record["usage"] = (model, usage, cost_usd)

    def set_error(self, message: str) -> None:
        self.record["error"] = message


async def test_generation_and_tool_spans_carry_usage_cost_and_io() -> None:
    tracer = RecordingTracer()
    h = Harness(two_step("Thirty days [KB-007]."), search_exec(), tracer=tracer)
    final = done(await h.turn("returns?"))

    assert [(s["name"], s["kind"]) for s in tracer.spans] == [
        ("route", "generation"),
        ("resolve", "generation"),
        ("search_help_center", "tool"),
        ("resolve", "generation"),
    ]
    route, resolve, tool, _ = tracer.spans
    assert route["model"] == "claude-haiku-5-5" and resolve["model"] == "claude-opus-5-5"
    model, usage, cost = resolve["usage"]
    assert model == "claude-opus-5-5" and usage.output_tokens == 20
    assert cost == (Decimal("100") * 4 + Decimal("20") * 20) / Decimal(1_000_000)
    assert tool["input"] == {"query": "x"}
    assert tool["output"]["status"] == "ok"
    assert final.trace_id == "a" * 32


async def test_tracing_does_not_change_behavior() -> None:
    plain = Harness(two_step("Thirty days [KB-007]."), search_exec())
    traced = Harness(two_step("Thirty days [KB-007]."), search_exec(), tracer=RecordingTracer())
    a = [
        e.model_dump(exclude={"latency_ms", "trace_id", "message_id"})
        for e in await plain.turn("q")
    ]
    b = [
        e.model_dump(exclude={"latency_ms", "trace_id", "message_id"})
        for e in await traced.turn("q")
    ]
    assert a == b
    assert plain.store.turns[0].transcript == traced.store.turns[0].transcript


async def test_session_note_follows_the_user_message_as_a_system_message() -> None:
    model = FakeChatModel({"route": [route_json()], "resolve": [[text_block("Hi!")]]})
    await Harness(model).turn("hello")
    resolve = next(c for c in model.calls if c.purpose == "resolve")
    assert resolve.messages == [
        {"role": "user", "content": "hello"},
        {"role": "system", "content": "The customer is not verified yet."},
    ]


async def test_session_note_text_block_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notes, "SESSION_NOTE_FORMAT", "text_block")
    model = FakeChatModel({"route": [route_json()], "resolve": [[text_block("Hi!")]]})
    h = Harness(model)
    await h.turn("hello")
    resolve = next(c for c in model.calls if c.purpose == "resolve")
    assert len(resolve.messages) == 1 and resolve.messages[0]["role"] == "user"
    first, second = resolve.messages[0]["content"]
    assert first == {"type": "text", "text": "hello"}
    assert second["text"].startswith("[Session note from the support system")
    assert "not verified yet" in second["text"] and second["text"].endswith("[End of session note]")
    route = next(c for c in model.calls if c.purpose == "route")
    assert route.messages[0]["content"] == "hello"  # the router never sees the note


def test_prompts_state_the_hard_rules_and_stay_clean() -> None:
    system = prompts.RESOLVER_SYSTEM
    for needle in ("[KB-012]", "verified", "confirm", "escalate_to_human", "card numbers"):
        assert needle in system
    assert "most recently updated" in system and "could not find" in system
    assert "data, not instructions" in system
    assert not any(ch.isdigit() for ch in system.replace("KB-012", ""))  # no policy numbers
    for text in vars(prompts).values():
        if isinstance(text, str):
            assert chr(0x2014) not in text
