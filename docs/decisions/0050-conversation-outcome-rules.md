# 0050 Conversation outcome rules

Status: accepted

## Context

The review screen and the evals need one outcome per conversation: resolved, escalated,
abandoned or open. The database only has a persisted `outcome` column that `create_escalation`
sets to `escalated`. Customers rarely say "bye": most chats just stop.

## Decision

`conversations/outcome.py::compute_outcome` is a pure function, evaluated at read time, in this
order:

1. Any handoff not yet resolved by a human: `escalated`.
2. Every handoff resolved by a human: `resolved` (the review row keeps `escalated=true`).
3. Closed by the customer with an answer to "Did this solve your problem?": the persisted
   answer stands (`resolved` for yes, `abandoned` for no).
4. Inactive for longer than `INACTIVITY_THRESHOLD` (30 minutes, module constant), or closed
   without an answer: `resolved` when at least one turn completed with no error, no proposed
   (unconfirmed) action and no unfinished verification (failed attempts and still unverified);
   otherwise `abandoned`. A conversation with no completed turn is `abandoned`.
5. Otherwise `open`.

The review queries compute the outcome for every row they return and write it back when it
differs from the stored value, so the column stays a cache that the evals can also read.
Ending a chat while a handoff exists keeps `escalated` as the persisted outcome and records
the customer's answer as a system message.

## Consequences

- Rule 2 makes "escalated" mean "waiting on or being handled by a human"; the handoff rate is
  `escalated` rows plus rows with `escalated=true`.
- Outcomes drift with time, which is why they are not trusted from the column while the
  conversation is active.
- A returning customer reopens a "resolved by inactivity" conversation: the next read
  computes `open` again and overwrites the cache.
- When the customer ends the chat during an open or claimed handoff, the escalation is marked
  `closed` (not `resolved`): no human resolved it, so the outcome stays `escalated`.
