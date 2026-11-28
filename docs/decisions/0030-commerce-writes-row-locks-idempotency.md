# 0030 - Commerce writes: row locks and idempotency in the service

## Status: accepted

## Context
Refunds, cancellations and address changes are irreversible and can be retried (tool retry,
duplicate model calls, concurrent conversations). The tool layer enforces policy, but a buggy
caller must not be able to corrupt data.

## Decision
Each write in `PostgresCommerceService` is one transaction that first locks the order row
(`SELECT ... FOR UPDATE`), then checks the idempotency key, then re-validates the rules
(refund <= current max refundable, cancel only pending/processing, address only
pending/processing and US only) and writes. Refund idempotency uses the unique
`refunds.idempotency_key`; cancel and address change use the `commerce_operations` ledger. A key
reused for a different amount, order or operation raises `InvalidRequest`. Cancel inserts a
`cancellation` refund by `system` for total minus prior refunds (key `<key>:cancel`).
Connection-level errors (OperationalError, InterfaceError, invalidated connections, OS
connection errors) map to `TransientCommerceError`.

## Consequences
- Concurrent writers on one order serialize; five parallel 30.00 refunds on an 82.05 order
  yield exactly two refunds (tested).
- A replay returns the original result even after the order moved on (a cancelled order still
  replays its own cancel key), which makes the executor's single retry safe after a commit.
- The service re-implements the policy checks the tool layer also performs; that duplication is
  deliberate defense in depth.
