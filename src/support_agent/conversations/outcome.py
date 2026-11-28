"""Conversation outcome rules, computed at read time and persisted once final.

Rules in priority order (see docs/decisions/0050-conversation-outcome-rules.md):

1. A conversation with a handoff that no human has resolved is ESCALATED.
2. A human resolved every handoff: RESOLVED.
3. The customer ended the chat: the persisted answer (RESOLVED or ABANDONED) stands.
4. Inactive past `INACTIVITY_THRESHOLD` with a completed turn, no pending action, no error and
   no unfinished verification: RESOLVED. Inactive past it with any of those left over, or with
   no completed turn at all: ABANDONED.
5. Otherwise OPEN.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from support_agent.contracts.conversations import ConversationStatus, Outcome
from support_agent.contracts.tools import PendingActionStatus, SessionState

INACTIVITY_THRESHOLD = timedelta(minutes=30)

FINAL_OUTCOMES = frozenset({Outcome.RESOLVED, Outcome.ABANDONED})


def compute_outcome(
    *,
    status: ConversationStatus,
    stored: Outcome,
    state: SessionState,
    escalation_statuses: Sequence[str],
    turn_count: int,
    last_turn_error: bool,
    updated_at: datetime,
    now: datetime,
    threshold: timedelta = INACTIVITY_THRESHOLD,
) -> Outcome:
    if escalation_statuses:
        if all(s == "resolved" for s in escalation_statuses):
            return Outcome.RESOLVED
        return Outcome.ESCALATED
    if status is ConversationStatus.CLOSED and stored in FINAL_OUTCOMES:
        return stored
    inactive = status is ConversationStatus.CLOSED or now - updated_at > threshold
    if not inactive:
        return Outcome.OPEN
    pending = any(a.status is PendingActionStatus.PROPOSED for a in state.pending_actions)
    unfinished_verification = not state.verified and state.failed_verification_attempts > 0
    if turn_count == 0 or last_turn_error or pending or unfinished_verification:
        return Outcome.ABANDONED
    return Outcome.RESOLVED
