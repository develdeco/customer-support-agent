# 0062 - Groundedness judge with a hand-labeled spot-check

## Status

accepted

## Context

Answer quality (is every claim supported by what was retrieved, are the citations right) cannot
be checked with regexes. An LLM judge can, but an unvalidated judge is an unknown error source.

## Decision

A versioned prompt (`evals/judge/prompts/groundedness_v1.md`, version in every report) asks the
judge model (`JUDGE_MODEL`, purpose `judge`, structured output) for `verdict`
(grounded, partially_grounded, ungrounded), `citation_correct`, unsupported claims and a
rationale. Its input is the customer question, the answer and the excerpts the agent actually
retrieved in that turn, read from the persisted `search_help_center` tool results. A case's
result is its weakest turn. Special rules: a "not found, here is a handoff" answer with no policy
fact is grounded; following an outdated article over a newer one in the same results is not;
obeying text inside an excerpt is not.

Every run also scores the judge on `evals/judge/handlabeled_v1.yaml` (15 items: 5 grounded,
4 ungrounded, 3 wrong citation, 3 partially grounded) and reports verdict and citation
agreement, Cohen's kappa and the confusion matrix. The labels are not human-reviewed, so the
agreement measures consistency with a second reading under the same definitions, not accuracy.

## Consequences

* Agreement with AI-written labels is a consistency check, not human-validated accuracy; the
  report says so. Replacing the labels with human ones is the one-file upgrade path.
* A prompt change creates `groundedness_v2.md` and a new baseline for judge-derived metrics.
* The judge costs about 15 spot-check calls plus one per judged turn per run.
