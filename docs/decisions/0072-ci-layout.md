# 0072 CI layout and manual evals

## Status
accepted

## Context
The repo needs fast feedback on every push, but the eval suite calls paid models.

## Decision
`ci.yml` runs on push and pull_request with three independent jobs (python, web, text) and
read-only permissions. Real-model evals live in `eval.yml`, `workflow_dispatch` only, and skip with
a notice when the API key secret is missing. Text hygiene (no em dash, no personal paths, only
example emails) is a small stdlib script so it also runs locally. Action majors are pinned.

## Consequences
- Pytest in CI needs Docker (Testcontainers); ubuntu-latest provides it.
- Eval results are not a merge gate; they are an artifact reviewed by a human.
