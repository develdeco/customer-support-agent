"""Deterministic per-turn guardrails (`TurnGuard`).

Skeleton status: handles the UI confirm/decline buttons only and passes replies through.
The commerce/tools/guardrails track adds text confirmation detection, the false-claim check,
card-number solicitation and cross-customer PII checks.
"""

from __future__ import annotations

from support_agent.contracts.tools import (
    ConfirmationUpdate,
    PendingActionStatus,
    ReplyCheck,
    SessionState,
    ToolCallRecord,
    utcnow,
)


class BasicTurnGuard:
    def on_user_message(
        self,
        state: SessionState,
        *,
        text: str,
        message_id: int,
        confirm_action_id: str | None,
        decline_action_id: str | None,
    ) -> ConfirmationUpdate:
        update = ConfirmationUpdate()
        for action in state.pending_actions:
            if action.status is not PendingActionStatus.PROPOSED:
                continue
            if action.id == confirm_action_id and message_id > action.proposed_after_message_id:
                action.status = PendingActionStatus.CONFIRMED
                action.confirmed_at = utcnow()
                action.confirmed_by_message_id = message_id
                update.confirmed.append(action.id)
            elif action.id == decline_action_id:
                action.status = PendingActionStatus.DECLINED
                update.declined.append(action.id)
        return update

    def check_reply(
        self,
        draft: str,
        *,
        state: SessionState,
        tool_calls: list[ToolCallRecord],
        customer_email: str | None,
    ) -> ReplyCheck:
        return ReplyCheck(ok=True, final_text=draft)
