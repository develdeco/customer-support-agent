# 0001 Stack and repository layout

Status: accepted

## Context
The stack is fixed up front: Python 3.12 with uv, FastAPI, Pydantic v2, SSE, LangGraph,
Anthropic models, Postgres 16 with pgvector, local fastembed embeddings, OpenTelemetry to
Langfuse, a light web UI, docker compose and a Makefile. The modules are built and tested
independently, so their boundaries have to be explicit.

## Decision
- One Python package `support_agent` under `src/` with one subpackage per module (`agent`,
  `retrieval`, `commerce`, `tools`, `guardrails`, `conversations`, `observability`, `api`,
  `seed`, `db`), plus top-level `evals/` and `web/`.
- All cross-module types live in `support_agent/contracts/` and change only as a deliberate
  step of their own. `wiring.py` is the single composition root; each module exposes its own
  factory so work on one module never edits another module's files.
- Direct dependencies are pinned exactly in `pyproject.toml`; `uv.lock` pins the rest. API
  details for the volatile libraries were verified against the installed versions first
  (`docs/inside-notes/research/`).

## Consequences
Each module owns its directory, and contract changes are a visible step of their own. The cost
is some indirection (factories, protocols) that a smaller codebase would not need.
