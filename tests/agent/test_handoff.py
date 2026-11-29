"""Explicit human handoff through the router: summarize, escalate via the tool, short reply."""

from __future__ import annotations

from support_agent.agent.models import FakeChatModel, text_block
from support_agent.agent.prompts import HANDOFF_REPLY
from support_agent.contracts.agent import EscalatedEvent, TextDelta, ToolFinished, ToolStarted
from support_agent.contracts.model import ContentBlock, ModelCall, ModelError, ModelResponse
from tests.agent.fakes import (
    Harness,
    ScriptedExecutor,
    assert_valid_transcript,
    done,
    kinds,
    route_json,
)

SUMMARY = "Customer asked for a human about a late order QM-100010; nothing was changed."


def handoff_model(*, summary_fails: bool = False) -> FakeChatModel:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json("human_handoff", wants_human=True)
        if call.purpose == "summarize":
            if summary_fails:
                raise ModelError("summarizer down", retryable=False)
            return [text_block(SUMMARY)]
        raise AssertionError("no resolver call expected on the handoff path")

    return FakeChatModel(script=script)


async def test_explicit_human_request_escalates_without_a_resolver_call() -> None:
    model = handoff_model()
    h = Harness(model)
    events = await h.turn("Let me talk to a real person about my late order")

    assert [c.purpose for c in model.calls] == ["route", "summarize"]
    assert model.calls[1].tools == []  # the summarizer carries no tool list or thinking history
    assert "late order" in model.calls[1].messages[0]["content"]
    assert h.executor.executed == [
        (
            "escalate_to_human",
            {"reason": "customer_requested_human", "summary": SUMMARY, "priority": "normal"},
        )
    ]
    assert kinds(events) == [
        "tool_started",
        "tool_finished",
        "text_delta",
        "escalated",
        "done",
    ]
    assert isinstance(events[0], ToolStarted) and events[0].name == "escalate_to_human"
    assert isinstance(events[1], ToolFinished) and events[1].status.value == "ok"
    escalated = events[3]
    assert isinstance(escalated, EscalatedEvent)
    assert escalated.escalation_id == "esc-1" and escalated.reason == "customer_requested_human"
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == HANDOFF_REPLY
    assert done(events).text == HANDOFF_REPLY
    assert done(events).intent == "human_handoff"

    turn = h.store.turns[0]
    assert turn.escalation_id == "esc-1"
    assert [c.name for c in turn.tool_calls] == ["escalate_to_human"]
    assert_valid_transcript(turn.transcript)
    assert [m["role"] for m in turn.transcript] == ["user", "system", "assistant"]


async def test_failed_summary_still_hands_off_with_a_deterministic_summary() -> None:
    h = Harness(handoff_model(summary_fails=True))
    events = await h.turn("human please")
    assert done(events).text == HANDOFF_REPLY
    summary = h.escalator.calls[0]["summary"]
    assert "human please" in summary and len(summary) >= 10


async def test_failed_escalation_is_not_claimed_and_the_resolver_takes_over() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json("human_handoff", wants_human=True)
        if call.purpose == "summarize":
            return [text_block(SUMMARY)]
        return [text_block("I could not reach the human team right now. Please try again soon.")]

    executor = ScriptedExecutor()
    executor.fail_escalation = True
    h = Harness(FakeChatModel(script=script), executor)
    events = await h.turn("human please")

    assert "escalated" not in kinds(events)
    assert done(events).text.startswith("I could not reach")
    assert HANDOFF_REPLY not in done(events).text
    assert_valid_transcript(h.store.turns[0].transcript)
