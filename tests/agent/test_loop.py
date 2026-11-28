"""The resolve <-> tools loop: tool use, step cap, stop reasons, replay and cache invariants."""

from __future__ import annotations

import json
from itertools import pairwise
from typing import Any

from support_agent.agent.models import FakeChatModel, ResolveCall, text_block, tool_use_block
from support_agent.agent.prompts import (
    REFUSAL_REPLY,
    RESOLVER_SYSTEM,
    STEP_CAP_REPLY,
    TRUNCATED_SUFFIX,
)
from support_agent.contracts.agent import TextDelta, ToolFinished, ToolStarted
from support_agent.contracts.model import ContentBlock, ModelCall, ModelResponse, Usage
from support_agent.contracts.tools import ToolContext, ToolResult
from tests.agent.fakes import (
    Harness,
    ScriptedExecutor,
    assert_valid_transcript,
    done,
    kinds,
    route_json,
    search_result,
)


def response(call: ModelCall, content: list[ContentBlock], stop: str) -> ModelResponse:
    return ModelResponse(
        model=call.model,
        content=content,
        stop_reason=stop,
        usage=Usage(input_tokens=100, output_tokens=20),
        latency_ms=1.0,
    )


def search_executor() -> ScriptedExecutor:
    def search(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return search_result("KB-007")

    return ScriptedExecutor({"search_help_center": search})


async def test_multi_step_tool_loop() -> None:
    model = FakeChatModel(
        {
            "route": [route_json("policy_question")],
            "resolve": [
                [tool_use_block("t1", "search_help_center", {"query": "returns"})],
                [tool_use_block("t2", "search_help_center", {"query": "refund timing"})],
                [text_block("Thirty days [KB-007].")],
            ],
        }
    )
    h = Harness(model, search_executor())
    events = await h.turn("How do returns work?")

    assert kinds(events) == [
        "tool_started",
        "tool_finished",
        "tool_started",
        "tool_finished",
        "text_delta",
        "text_delta",
        "done",
    ]
    assert isinstance(events[0], ToolStarted) and isinstance(events[1], ToolFinished)
    assert done(events).intent == "policy_question"
    assert h.executor.executed == [
        ("search_help_center", {"query": "returns"}),
        ("search_help_center", {"query": "refund timing"}),
    ]
    streamed = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert streamed == done(events).text == "Thirty days [KB-007]."
    transcript = h.store.turns[0].transcript
    assert_valid_transcript(transcript)
    assert [m["role"] for m in transcript] == [
        "user",
        "system",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]


async def test_step_cap_answers_every_tool_use_and_ends_without_tools() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json("order_status")
        if isinstance(call, ResolveCall) and call.tool_choice == {"type": "none"}:
            return [text_block("I could only partly check. Here is what I found.")]
        n = len([m for m in call.messages if m["role"] == "assistant"])
        return [
            tool_use_block(f"a{n}", "get_order", {"order_number": "QM-100001"}),
            tool_use_block(f"b{n}", "get_order", {"order_number": "QM-100002"}),
        ]

    model = FakeChatModel(script=script)
    h = Harness(model, max_steps=3)
    events = await h.turn("Where are my orders?")

    resolves = [c for c in model.calls if c.purpose == "resolve"]
    assert len(resolves) == 4  # 3 steps + the final no-tools call
    assert isinstance(resolves[-1], ResolveCall) and resolves[-1].tool_choice == {"type": "none"}
    assert all(c.tools == resolves[0].tools for c in resolves)  # tool list unchanged
    assert len(h.executor.executed) == 6  # all calls of the capped step still ran
    assert done(events).text == "I could only partly check. Here is what I found."
    assert_valid_transcript(h.store.turns[0].transcript)


async def test_step_cap_final_call_that_still_uses_tools_ends_with_safe_reply() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        return [tool_use_block(f"t{len(call.messages)}", "get_order", {"order_number": "QM-1"})]

    h = Harness(FakeChatModel(script=script), max_steps=2)
    events = await h.turn("loop forever")

    assert done(events).text == STEP_CAP_REPLY
    assert len(h.executor.executed) == 2  # the ignored final tool_use was not executed
    transcript = h.store.turns[0].transcript
    assert_valid_transcript(transcript)
    assert transcript[-1]["content"][0]["text"] == STEP_CAP_REPLY


async def test_refusal_gets_a_safe_reply_and_runs_no_tools() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        return response(call, [tool_use_block("t1", "issue_refund", {})], "refusal")

    h = Harness(FakeChatModel(script=script))
    events = await h.turn("do something odd")

    assert done(events).text == REFUSAL_REPLY
    assert "human" in REFUSAL_REPLY
    assert h.executor.executed == []
    transcript = h.store.turns[0].transcript
    assert_valid_transcript(transcript)
    assert not any("tool_use" in json.dumps(m) for m in transcript)  # partial content not stored


async def test_max_tokens_never_executes_a_truncated_tool_use() -> None:
    calls = {"n": 0}

    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        calls["n"] += 1
        if calls["n"] == 1:
            return response(
                call, [tool_use_block("t1", "issue_refund", {"order_numb": "QM"})], "max_tokens"
            )
        return [text_block("Let me try that again. Which order do you mean?")]

    h = Harness(FakeChatModel(script=script))
    events = await h.turn("refund please")

    assert h.executor.executed == []
    transcript = h.store.turns[0].transcript
    assert_valid_transcript(transcript)
    result = transcript[3]["content"][0]
    assert result["tool_use_id"] == "t1" and result["is_error"] is True
    assert "Not run" in result["content"]
    assert done(events).text.startswith("Let me try that again")


async def test_max_tokens_text_reply_is_marked_as_cut_short() -> None:
    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        return response(call, [text_block("First point. Second point. Third poi")], "max_tokens")

    h = Harness(FakeChatModel(script=script))
    text = done(await h.turn("tell me everything")).text
    assert text == "First point. Second point." + TRUNCATED_SUFFIX


async def test_pause_turn_continues_with_the_partial_assistant_turn() -> None:
    calls = {"n": 0}

    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json()
        calls["n"] += 1
        if calls["n"] == 1:
            return response(call, [text_block("Checking")], "pause_turn")
        return [text_block("All done.")]

    model = FakeChatModel(script=script)
    h = Harness(model)
    events = await h.turn("hi")

    second = [c for c in model.calls if c.purpose == "resolve"][1]
    assert second.messages[-1] == {"role": "assistant", "content": [text_block("Checking")]}
    assert done(events).text == "All done."


async def test_two_turn_replay_and_cache_invariants() -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    seen_intents = iter(["policy_question", "order_status"])

    def script(call: ModelCall) -> list[ContentBlock] | ModelResponse:
        if call.purpose == "route":
            return route_json(next(seen_intents))
        last = call.messages[-1]
        if last["role"] == "user" and isinstance(last["content"], list):
            return [thinking, text_block("It is [KB-007].")]
        if len([m for m in call.messages if m["role"] == "assistant"]) == 0:
            return [thinking, tool_use_block("t1", "search_help_center", {"query": "x"})]
        return [thinking, text_block("Second answer.")]

    model = FakeChatModel(script=script)
    h = Harness(model, search_executor())
    await h.turn("first question")
    first = h.store.turns[0].transcript
    assert first[2]["content"][0] == thinking  # thinking block stored unchanged
    await h.turn("second question")

    resolves = [c for c in model.calls if c.purpose == "resolve"]
    assert len(resolves) == 3
    # Turn 2's first resolve call replays turn 1 exactly, then appends.
    replay = resolves[2].messages
    assert replay[: len(first)] == first
    assert replay[len(first)]["content"] == "second question"
    # System prompt and tools byte-identical on every call, whatever the intent was.
    assert {c.system for c in resolves} == {RESOLVER_SYSTEM}
    assert len({json.dumps(c.tools) for c in resolves}) == 1
    # History is append-only within and across calls.
    for earlier, later in pairwise(resolves):
        assert later.messages[: len(earlier.messages)] == earlier.messages
    assert_valid_transcript(first)
    assert_valid_transcript(h.store.turns[1].transcript)


async def test_event_order_ends_with_done() -> None:
    model = FakeChatModel(
        {"route": [route_json()], "resolve": [[text_block("Hello there, how can I help?")]]}
    )
    events = await Harness(model).turn("hi")
    assert kinds(events)[-1] == "done"
    assert kinds(events).count("done") == 1
