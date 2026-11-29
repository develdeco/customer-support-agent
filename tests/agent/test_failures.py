"""Model failures, router failures and tool failures."""

from __future__ import annotations

from typing import Any

from support_agent.agent.graph import irreversible_failure_streak
from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.agent.prompts import (
    FALLBACK_AFTER_ACTION_REPLY,
    FALLBACK_REPLY,
    TOOL_FAILURE_HANDOFF_REPLY,
)
from support_agent.contracts.agent import EscalatedEvent, TextDelta, TurnError
from support_agent.contracts.model import (
    ContentBlock,
    ModelCall,
    ModelError,
    ModelResponse,
    TextCallback,
    Usage,
)
from support_agent.contracts.tools import ToolContext, ToolResult, ToolStatus
from tests.agent.fakes import (
    Harness,
    ScriptedExecutor,
    assert_valid_transcript,
    done,
    kinds,
    route_json,
)


def failing_resolver(error: ModelError, *, fail_times: int) -> FakeChatModel:
    state = {"failed": 0}

    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        if state["failed"] < fail_times:
            state["failed"] += 1
            raise error
        return [text_block("Recovered answer.")]

    return FakeChatModel(script=script)


async def test_model_error_gives_the_fallback_reply_after_one_retry() -> None:
    model = failing_resolver(ModelError("overloaded", retryable=True), fail_times=99)
    h = Harness(model)
    events = await h.turn("hello")

    assert [c.purpose for c in model.calls].count("resolve") == 2  # one attempt + one retry
    assert kinds(events)[-2:] == ["error", "done"]
    assert isinstance(events[-2], TurnError) and events[-2].retryable
    assert done(events).text == FALLBACK_REPLY
    turn = h.store.turns[0]
    assert turn.error and "overloaded" in turn.error
    assert_valid_transcript(turn.transcript)  # user, note, fallback assistant


async def test_one_graph_retry_can_recover() -> None:
    h = Harness(failing_resolver(ModelError("blip", retryable=True), fail_times=1))
    events = await h.turn("hello")
    assert done(events).text == "Recovered answer."
    assert not any(isinstance(e, TurnError) for e in events)


async def test_non_retryable_model_error_is_not_retried() -> None:
    model = failing_resolver(ModelError("bad request", retryable=False), fail_times=99)
    events = await Harness(model).turn("hello")
    assert [c.purpose for c in model.calls].count("resolve") == 1
    assert done(events).text == FALLBACK_REPLY


class StreamThenFail:
    """Streams a few characters, then the connection drops."""

    def __init__(self) -> None:
        self.resolve_calls = 0

    async def complete(self, call: ModelCall, on_text: TextCallback | None = None) -> ModelResponse:
        if call.purpose == "route":
            return ModelResponse(
                model=call.model,
                content=route_json(),
                stop_reason="end_turn",
                usage=Usage(),
                latency_ms=1.0,
            )
        self.resolve_calls += 1
        if on_text:
            await on_text("Your order is")
        raise ModelError("stream interrupted", retryable=True)


async def test_no_retry_once_text_was_streamed() -> None:
    model = StreamThenFail()
    events = await Harness(model).turn("where is my order")
    assert model.resolve_calls == 1
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Your order is"]
    assert done(events).text == FALLBACK_REPLY  # the authoritative text replaces the fragment


async def test_error_after_an_executed_action_never_says_nothing_changed() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        if len(call.messages) < 4:
            return [tool_use_block("t1", "cancel_order", {"order_number": "QM-100008"})]
        raise ModelError("down", retryable=False)

    h = Harness(FakeChatModel(script=script))
    events = await h.turn("cancel QM-100008, yes")
    assert done(events).text == FALLBACK_AFTER_ACTION_REPLY
    assert "Nothing was changed" not in done(events).text
    transcript = h.store.turns[0].transcript
    assert_valid_transcript(transcript)  # the executed tool call stays in the transcript
    assert any("tool_result" in str(m) for m in transcript)


async def test_router_failure_never_blocks_resolution() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            raise ModelError("router down", retryable=False)
        return [text_block("Happy to help.")]

    events = await Harness(FakeChatModel(script=script)).turn("hi")
    assert done(events).text == "Happy to help."
    assert done(events).intent is None


async def test_router_garbage_never_blocks_resolution() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return ModelResponse(
                model=call.model,
                content=[text_block("not json")],
                stop_reason="max_tokens",
                usage=Usage(),
                latency_ms=1.0,
            )
        return [text_block("Happy to help.")]

    events = await Harness(FakeChatModel(script=script)).turn("hi")
    assert done(events).text == "Happy to help."


def refund_script(max_refund_calls: int) -> Any:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json("order_action")
        if call.purpose == "summarize":
            return [text_block("Customer wants a refund; the refund tool kept failing.")]
        attempts = sum(
            1 for m in call.messages if m["role"] == "assistant" and "tool_use" in str(m)
        )
        if attempts < max_refund_calls:
            return [tool_use_block(f"r{attempts}", "issue_refund", {"order_number": "QM-100001"})]
        return [text_block("I could not issue the refund; nothing was changed. Want a human?")]

    return script


def erroring_refund(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    return ToolResult(status=ToolStatus.ERROR, message="payments timed out", guardrail=None)


async def test_two_failed_irreversible_calls_auto_escalate() -> None:
    model = FakeChatModel(script=refund_script(5))
    h = Harness(model, ScriptedExecutor({"issue_refund": erroring_refund}))
    events = await h.turn("refund QM-100001")

    assert [n for n, _ in h.executor.executed] == [
        "issue_refund",
        "issue_refund",
        "escalate_to_human",
    ]
    assert h.escalator.calls[0]["reason"] == "tool_failure"
    assert h.escalator.calls[0]["summary"].startswith("Customer wants a refund")
    assert done(events).text == TOOL_FAILURE_HANDOFF_REPLY
    assert "refund has been" not in done(events).text
    assert [e.reason for e in events if isinstance(e, EscalatedEvent)] == ["tool_failure"]
    assert_valid_transcript(h.store.turns[0].transcript)
    assert [c.purpose for c in model.calls if c.purpose == "resolve"] == ["resolve", "resolve"]


async def test_a_single_failed_irreversible_call_does_not_auto_escalate() -> None:
    model = FakeChatModel(script=refund_script(1))
    h = Harness(model, ScriptedExecutor({"issue_refund": erroring_refund}))
    events = await h.turn("refund QM-100001")

    assert h.escalator.calls == []
    assert done(events).text.startswith("I could not issue the refund")
    assert "escalated" not in kinds(events)


async def test_failed_handoff_after_tool_failures_falls_back_to_the_no_tools_call() -> None:
    model = FakeChatModel(script=refund_script(5))
    executor = ScriptedExecutor({"issue_refund": erroring_refund})
    executor.fail_escalation = True
    h = Harness(model, executor)
    events = await h.turn("refund QM-100001")

    last_resolve = [c for c in model.calls if c.purpose == "resolve"][-1]
    assert getattr(last_resolve, "tool_choice", None) == {"type": "none"}
    assert "escalated" not in kinds(events)
    assert_valid_transcript(h.store.turns[0].transcript)


def test_failure_streak_spans_turns_and_resets_on_non_error() -> None:
    def pair(tid: str, status: str) -> list[dict[str, Any]]:
        return [
            {"role": "assistant", "content": [tool_use_block(tid, "issue_refund", {})]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": tid,
                        "content": f'{{"status": "{status}"}}',
                    }
                ],
            },
        ]

    assert irreversible_failure_streak(pair("a", "error") + pair("b", "error")) == 2
    assert irreversible_failure_streak(pair("a", "error") + pair("b", "needs_confirmation")) == 0
    assert (
        irreversible_failure_streak(pair("a", "error") + pair("b", "ok") + pair("c", "error")) == 1
    )
