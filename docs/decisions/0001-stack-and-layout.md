# 0001 Stack and repository layout

Status: accepted

## Context
The brief fixes the stack: Python 3.12 with uv, FastAPI, Pydantic v2, SSE, LangGraph,
Anthropic models, Postgres 16 with pgvector, local fastembed embeddings, OpenTelemetry to
Langfuse, a light web UI, docker compose and a Makefile. Six workstreams had to proceed in
parallel without stepping on each other.

## Decision
- One Python package `support_agent` under `src/` with one subpackage per module (`agent`,
  `retrieval`, `commerce`, `tools`, `guardrails`, `conversations`, `observability`, `api`,
  `seed`, `db`), plus top-level `evals/` and `web/`.
- All cross-module types live in `support_agent/contracts/` and change only through the
  orchestrator. `wiring.py` is the single composition root; each module exposes its own
  factory so parallel work never edits the same file.
- Direct dependencies are pinned exactly in `pyproject.toml`; `uv.lock` pins the rest. API
  details for the volatile libraries were verified against the installed versions first
  (`docs/research/`).

## Consequences
Directory ownership maps one-to-one to workstreams. Contract changes are a visible, reviewed
step. The cost is some indirection (factories, protocols) that a single-author codebase would
not need.
