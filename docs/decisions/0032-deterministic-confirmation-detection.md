# 0032 - Deterministic confirmation detection

## Status: accepted

## Context
Customers confirm in free text ("yes please", "go ahead"). An LLM judge would make the
safety-critical step nondeterministic and cost a call per turn.

## Decision
`classify_reply` is allowlist based: a message confirms only if it has no question mark,
negation or hedge, is at most 12 words, contains an affirmative, and every word comes from a
small filler list (order numbers are ignored). A new amount, address or request therefore never
counts. Declines are short messages with an explicit decline phrase and no conditional. A
message with both is unclear. Targets: with exactly one PROPOSED action it is that action; with
several, the order number named in the message must select exactly one; declines without an
order number decline all proposals (safe direction). Button ids bypass text analysis.

## Consequences
- Unusual but valid phrasings leave the action PROPOSED and the model asks again; the cost of a
  miss is one extra turn, the cost of a false confirmation would be an unwanted refund.
- Replies are English only.
