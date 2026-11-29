# 0031 - Two-phase confirmation for irreversible tools

## Status: accepted

## Context
The model may call tools in any order with any arguments. A prompt cannot be the only thing
standing between a customer and an unwanted refund.

## Decision
`tools/actions.py` implements the protocol shared by issue_refund, cancel_order and
update_shipping_address. A call becomes an `ActionPlan` (tool, normalized arguments, execute
callback). Matching is by tool plus match keys (order number upper-case, amount in cents,
whitespace/case-normalized address); the free-text reason is excluded. Flow: executed in this
same customer message -> replay the stored result; CONFIRMED -> execute with idempotency key =
action id and mark EXECUTED; PROPOSED -> return needs_confirmation again; otherwise supersede
unexecuted actions for the same tool and order and record a new PROPOSED action. Only
`TurnGuard.on_user_message` can set CONFIRMED, and only from a message id greater than
`proposed_after_message_id`. For proposals the handler pre-checks live eligibility, max and
limit; for a confirmed action the service re-checks inside its locked transaction, so a retry
after a commit still replays instead of being denied by its own effect.

## Consequences
- An identical call on a later customer message is a new proposal, never a silent no-op.
- The auto-approval limit is re-checked at execution time.
- Account tools are gated on verification in `DefaultToolExecutor.execute` before any handler.
