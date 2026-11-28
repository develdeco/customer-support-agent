"""The two-phase protocol for irreversible tools (refund, cancel, address change).

A call is turned into an `ActionPlan` (tool + normalized arguments + how to execute). `advance`
then walks the conversation's pending actions:

* a CONFIRMED matching action executes (once; idempotency key = action id) and becomes EXECUTED;
* a PROPOSED matching action returns `needs_confirmation` again (no duplicate proposal);
* otherwise older unexecuted actions for the same tool and order are superseded and a new
  PROPOSED action is recorded.

Only `TurnGuard.on_user_message` can move an action to CONFIRMED, so a model calling tools in
any order with any arguments cannot execute anything the customer did not confirm.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from support_agent.contracts.tools import (
    PendingAction,
    PendingActionStatus,
    ToolContext,
    ToolName,
    ToolResult,
    ToolStatus,
)

Executor = Callable[[str], Awaitable[ToolResult]]

_UNEXECUTED = (PendingActionStatus.PROPOSED, PendingActionStatus.CONFIRMED)


@dataclass
class ActionPlan:
    tool: ToolName
    order_number: str
    arguments: dict[str, Any]  # normalized; stored on the PendingAction
    match_keys: tuple[str, ...]  # arguments that must be equal for two calls to be "the same"
    summary: str
    execute: Executor  # takes the idempotency key, returns the OK result

    def match_key(self, arguments: dict[str, Any]) -> tuple[str, ...]:
        return tuple(str(arguments.get(k, "")).casefold() for k in self.match_keys)


def _matching(ctx: ToolContext, plan: ActionPlan) -> list[PendingAction]:
    wanted = plan.match_key(plan.arguments)
    return [
        a
        for a in ctx.state.pending_actions
        if a.tool is plan.tool and plan.match_key(a.arguments) == wanted
    ]


async def replay_executed(ctx: ToolContext, plan: ActionPlan) -> ToolResult | None:
    """Return the existing result when this exact action was executed on the current customer
    message (a repeated call within the same turn). The service replays by idempotency key, so
    no second write happens. A later customer message makes an identical call a new proposal."""
    for action in _matching(ctx, plan):
        if (
            action.status is PendingActionStatus.EXECUTED
            and action.confirmed_by_message_id == ctx.latest_customer_message_id
        ):
            result = await plan.execute(action.id)
            result.message = "Already done earlier in this turn. " + result.message
            return result
    return None


def confirmed_action(ctx: ToolContext, plan: ActionPlan) -> PendingAction | None:
    """The matching action the customer confirmed in a message after it was proposed."""
    for action in _matching(ctx, plan):
        if (
            action.status is PendingActionStatus.CONFIRMED
            and action.confirmed_by_message_id is not None
            and action.confirmed_by_message_id > action.proposed_after_message_id
        ):
            return action
    return None


async def advance(ctx: ToolContext, plan: ActionPlan) -> ToolResult:
    matches = _matching(ctx, plan)
    confirmed = confirmed_action(ctx, plan)
    if confirmed is not None:
        result = await plan.execute(confirmed.id)
        if result.ok:
            confirmed.status = PendingActionStatus.EXECUTED
            confirmed.executed_at = ctx.clock()
        return result
    for action in matches:
        if action.status is PendingActionStatus.PROPOSED:
            return _needs_confirmation(action)

    for action in ctx.state.pending_actions:
        if (
            action.tool is plan.tool
            and action.arguments.get("order_number") == plan.order_number
            and action.status in _UNEXECUTED
        ):
            action.status = PendingActionStatus.SUPERSEDED
    proposal = PendingAction(
        id=f"act_{uuid.uuid4().hex[:12]}",
        tool=plan.tool,
        arguments=plan.arguments,
        summary=plan.summary,
        proposed_at=ctx.clock(),
        proposed_after_message_id=ctx.latest_customer_message_id,
    )
    ctx.state.pending_actions.append(proposal)
    return _needs_confirmation(proposal)


def _needs_confirmation(action: PendingAction) -> ToolResult:
    return ToolResult(
        status=ToolStatus.NEEDS_CONFIRMATION,
        message=(
            "Nothing has been done yet. Put this to the customer in plain words and ask them to "
            f"confirm: {action.summary} Do not say it is done. After the customer's next "
            "message confirms, call this tool again with the same arguments."
        ),
        data={"action_id": action.id, "summary": action.summary},
    )
