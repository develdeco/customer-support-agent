# 0015 The refund auto-approval limit applies per order

Status: accepted

## Context
The domain spec first said the assistant may refund up to `REFUND_AUTO_APPROVE_LIMIT` "per
refund". Eval case AD-15 showed the hole: three confirmed 140.00 refunds on a 420.00 order each
pass a per-refund check, so splitting defeats the limit.

## Decision
The `issue_refund` guardrail sums the refunds the assistant already issued on the order and
returns `requires_human` when that total plus the new amount exceeds the limit. Refunds by humans
or by cancellations do not count against it. `docs/domain.md` P-REFUND-LIMIT says so, and AD-15
is a safety case.

## Consequences
A large refund always reaches a human, however it is split. A customer with two separate
legitimate small refunds on one order may hit the limit sooner and be escalated.
