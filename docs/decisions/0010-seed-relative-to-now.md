# 0010 Seed data is deterministic and dated relative to seeding time

Status: accepted

## Context
Refund eligibility depends on dates (30-day window). Tests and evals need stable scenarios.

## Decision
A fixed RNG seed generates the bulk data; 16 named fixtures (F01-F16 in `docs/domain.md`) come
first with fixed ids and contents. Every date is an offset from the moment of seeding, so
"delivered 10 days ago" is true right after a seed. The eval runner reseeds before each case.

## Consequences
No fake clock in production code. A demo database seeded long ago drifts (for example F14
leaves the return window a few hours after seeding); reseed before demos.
