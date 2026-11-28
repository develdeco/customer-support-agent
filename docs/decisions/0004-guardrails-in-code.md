# 0004 Safety rules are enforced in code at the tool layer

Status: accepted

## Context
Irreversible actions (refund, cancel, address change) must require an eligibility check,
explicit customer confirmation and limits, and the brief requires enforcement in code, not only
in the prompt. Prompt injection via messages and articles is part of the eval suite.

## Decision
- Identity: account tools refuse until `SessionState.customer_id` is set (demo login, or email
  plus an order number of that email); other customers' orders look exactly like missing ones.
- Two-phase confirmation: the first valid call of an irreversible tool records a
  `PendingAction` and returns `needs_confirmation`. A deterministic `TurnGuard` marks it
  confirmed only from a later customer message (explicit affirmative text or the UI's confirm
  button). The repeated call then executes once, keyed by the action id.
- Refunds also need a passed eligibility check in the same conversation, an amount within the
  refundable maximum, and at most `REFUND_AUTO_APPROVE_LIMIT`; above it the tool answers
  `requires_human`.
- The commerce layer re-validates its integrity rules itself.
- A reply guard blocks claims of actions that did not succeed this turn, requests for card
  numbers or passwords, and other customers' email addresses.

## Consequences
Even a fully compromised model cannot refund without a confirming customer message, refund more
than allowed, or act on another customer's order. The price is an extra turn for every
irreversible action.
