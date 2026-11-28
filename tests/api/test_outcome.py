"""Outcome rules: pure function, plus read-time computation and persistence over the API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from support_agent.contracts.conversations import ConversationStatus, Outcome
from support_agent.contracts.tools import (
    PendingAction,
    PendingActionStatus,
    SessionState,
    ToolName,
)
from support_agent.conversations.outcome import INACTIVITY_THRESHOLD, compute_outcome
from tests.api.conftest import Api

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
OLD = NOW - INACTIVITY_THRESHOLD - timedelta(minutes=1)
RECENT = NOW - timedelta(minutes=5)


def outcome(**overrides: object) -> Outcome:
    args: dict[str, object] = {
        "status": ConversationStatus.ACTIVE,
        "stored": Outcome.OPEN,
        "state": SessionState(),
        "escalation_statuses": [],
        "turn_count": 1,
        "last_turn_error": False,
        "updated_at": RECENT,
        "now": NOW,
    }
    args.update(overrides)
    return compute_outcome(**args)  # type: ignore[arg-type]


def pending_state() -> SessionState:
    return SessionState(
        customer_id=1,
        pending_actions=[
            PendingAction(
                id="a1",
                tool=ToolName.CANCEL_ORDER,
                arguments={},
                summary="Cancel QM-100008",
                proposed_at=NOW,
                proposed_after_message_id=1,
            )
        ],
    )


def test_recent_conversation_is_open() -> None:
    assert outcome() is Outcome.OPEN


def test_open_escalation_wins_over_everything() -> None:
    assert outcome(escalation_statuses=["open"], updated_at=OLD) is Outcome.ESCALATED
    assert outcome(escalation_statuses=["claimed"]) is Outcome.ESCALATED


def test_human_resolved_handoff_is_resolved() -> None:
    assert outcome(escalation_statuses=["resolved"]) is Outcome.RESOLVED


def test_customer_answer_stands_once_closed() -> None:
    closed = ConversationStatus.CLOSED
    assert outcome(status=closed, stored=Outcome.RESOLVED) is Outcome.RESOLVED
    assert outcome(status=closed, stored=Outcome.ABANDONED) is Outcome.ABANDONED


def test_inactive_completed_turn_is_resolved() -> None:
    assert outcome(updated_at=OLD) is Outcome.RESOLVED


def test_inactive_with_pending_action_is_abandoned() -> None:
    assert outcome(updated_at=OLD, state=pending_state()) is Outcome.ABANDONED


def test_confirmed_action_does_not_count_as_pending() -> None:
    state = pending_state()
    state.pending_actions[0].status = PendingActionStatus.EXECUTED
    assert outcome(updated_at=OLD, state=state) is Outcome.RESOLVED


def test_inactive_unfinished_verification_is_abandoned() -> None:
    state = SessionState(failed_verification_attempts=2)
    assert outcome(updated_at=OLD, state=state) is Outcome.ABANDONED


def test_inactive_after_error_or_without_turns_is_abandoned() -> None:
    assert outcome(updated_at=OLD, last_turn_error=True) is Outcome.ABANDONED
    assert outcome(updated_at=OLD, turn_count=0) is Outcome.ABANDONED


async def test_outcome_is_computed_at_read_time_and_persisted(api: Api) -> None:
    agent = await api.agent()
    conversation_id = await api.new_conversation()
    await api.say(conversation_id, "How long do I have to return an item?")

    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert [r["outcome"] for r in rows] == ["open"]

    async with api.engine.begin() as conn:
        await conn.execute(text("update conversations set updated_at = now() - interval '2 hours'"))
    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert [r["outcome"] for r in rows] == ["resolved"]
    async with api.engine.connect() as conn:
        stored = (await conn.execute(text("select outcome from conversations"))).scalar_one()
    assert stored == "resolved"

    only_open = await api.client.get(
        "/api/review/conversations", params={"outcome": "open"}, headers=agent
    )
    assert only_open.json() == []


@pytest.mark.parametrize(("solved", "expected"), [(True, "resolved"), (False, "abandoned")])
async def test_end_chat_records_the_answer(api: Api, solved: bool, expected: str) -> None:
    agent = await api.agent()
    conversation_id = await api.new_conversation()
    await api.say(conversation_id, "How long do I have to return an item?")
    r = await api.client.post(f"/api/conversations/{conversation_id}/end", json={"solved": solved})
    assert r.status_code == 200 and r.json()["status"] == "closed"
    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert rows[0]["outcome"] == expected
    # Closed conversations take no more customer turns.
    again = await api.client.post(
        f"/api/conversations/{conversation_id}/messages", json={"text": "hello"}
    )
    assert again.status_code == 409
