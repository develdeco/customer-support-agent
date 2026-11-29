# 0061 - In-process runner with one database per worker

## Status

accepted

## Context

Evals must exercise the real graph, tools, guardrails, retrieval and Postgres, and must be
repeatable: every case needs the same seeded data and a clean conversation table. Going through
HTTP and SSE would add moving parts and parsing without testing anything the in-process path
does not already cover.

## Decision

`python -m evals.run` builds `support_agent.wiring.build_container` per worker and drives turns
with `container.runner.run_turn(TurnRequest(...))`. Each worker owns a database
`<EVAL_DATABASE_URL name>_w<i>` (dropped and recreated per run), so parallel cases never share
rows. The help center is indexed once with the real embedder (a caching wrapper hands the same
vectors to every worker database). Before each case `seed_commerce(engine, now)` truncates
conversations and commerce tables and reseeds with a fresh `now`. Demo login is a conversation
created with `SessionState(customer_id, verified_via="demo_login")`. Workers run as asyncio
tasks in one process (`--workers`, default 4).

## Consequences

* A case costs a reseed (one bulk insert) but is isolated; no test order dependence.
* The chat model is injected, so the same runner is exercised offline with a scripted fake
  model on Testcontainers (`tests/evals/test_e2e.py`).
* One process shares one event loop and one fastembed model; `--workers` is bounded by API rate
  limits more than CPU.
* The DB server must allow `CREATE DATABASE` and the pgvector extension (the compose Postgres does).
