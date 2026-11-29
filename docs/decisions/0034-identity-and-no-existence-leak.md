# 0034 - Verification lockout and no existence leak

## Status: accepted

## Context
P-VERIFY: only verified customers may see or act on their own orders; probing must not reveal
which emails or orders exist.

## Decision
`verify_customer` returns one generic failure message whichever of email or order is wrong and
counts failures in `SessionState.failed_verification_attempts`; at 3 it answers DENIED
(guardrail P-VERIFY) even for correct credentials and suggests a human. A conversation that is
already verified keeps its identity and ignores further verify calls. Ownership is checked in
every account handler: an order of another customer returns the same NOT_FOUND result (message,
data, guardrail) as a nonexistent order, and the message does not echo the order number.

## Consequences
- Lockout is per conversation; a new conversation resets it (rate limiting across
  conversations belongs to the API layer).
- Transient failures during verification do not count as attempts.
