# 0012 The API refuses to start without model configuration

Status: accepted

## Context
Model IDs must come from the environment. A server that starts and then fails on the first chat
message hides the problem.

## Decision
Building the production container requires `ROUTER_MODEL`, `RESOLVER_MODEL` and
`ANTHROPIC_API_KEY`; startup fails with a message naming what is missing and pointing to
`.env.example`. Tests and the UI devserver inject a fake model explicitly.

## Consequences
`docker compose up` needs `.env` (copied from `.env.example` with the key filled in).
