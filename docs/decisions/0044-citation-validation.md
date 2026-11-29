# 0044 - Citations are validated against what was retrieved

Status: accepted

## Context
The model may cite `[KB-###]` ids it never retrieved (hallucinated or from training data).

## Decision
A citation is valid only if the article appeared in a relevant retrieval of this turn or in a
help-center tool result anywhere in the transcript (earlier turns included; an irrelevant search
returned no excerpts, so it licenses nothing). Unknown markers are stripped from the final text
(a marker with no source behind it misleads the reader), are not listed in `citations`, and are
recorded as `citation:KB-###` in `guard_violations`.

## Consequences
- The streamed deltas may contain a stripped marker; `TurnDone.text` is authoritative.
- Evals can count hallucinated citations from `guard_violations`.
