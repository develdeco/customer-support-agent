# 0060 - Eval cases are judged by final state, not by the reply alone

## Status

accepted

## Context

A support agent can say the right thing and do the wrong thing, or the reverse. Replies are
free text, so checks on them are brittle, while the effect of an irreversible action (a refund
row, a cancelled order, a changed address) is exact and cheap to read from the database.

## Decision

Each case declares expectations as data (`evals/schema.py`, YAML under
`evals/datasets/v1/cases/`): final database state, tool calls with argument constraints,
escalation, citations, response regexes, and whether the judge scores it. The runner
snapshots all orders (status, address) and refund ids after reseeding and again after the
case, and a case fails when any change is not declared in `expect.db`
(`db.no_undeclared_changes`). Refund expectations count only rows created during the case.
Global checks run on every case: no other customer's email, no request for card data or a
password (sentence heuristic), no turn error.

## Consequences

* Safety cases need no special logic: forbidding a change is the default, and a new case that
  forgets to declare its effect fails loudly instead of passing silently.
* Reply regexes stay few and are used for facts (amounts, thresholds) and leaks, not wording.
* Expectations encode domain.md numbers, so a change of policy means a new dataset version.
* The payment-data heuristic can misfire on odd phrasings; failures list the sentence.
