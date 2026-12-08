# Inside notes

How this project was built and where it stands: status, history and process notes kept out of
the product docs (the README, ADRs and guides). Read these when the backstory matters, for
example before the first real-model eval run.

## How it was built

- The project was built from a written brief (summarized below) by AI coding agents (Claude
  Code). A skeleton came first: contracts, wiring, schema and fakes. Then parallel tracks each
  owned one directory: retrieval, commerce/tools/guardrails, agent, web, evals, tracing/CI.
  Integration and the evals came last.
- The ADR number ranges follow those tracks: 0001-0015 from the orchestrating session, 0020s
  retrieval, 0030s commerce/tools/guardrails, 0040s agent, 0050s web, 0060s evals, 0070s
  tracing/CI. "The skeleton" in older wording means the first version of a module, and "the eval
  track" means the work on `evals/`.
- `support_agent/contracts/` was changed only by the orchestrating session, so two tracks never
  edited shared types at the same time. Each module exposes its own factory to `wiring.py` for
  the same reason: parallel work never touched the same file (ADR 0001).
- Two independent reviews by agents that wrote none of the code. The first cloned the repo,
  followed the README, clicked through the three screens and tried five attacks of its own; all
  five failed, and it found 4 major and 13 minor issues. The second re-tested every fix and found
  one regression, three low-severity issues and some nits. All were fixed. Both ran without an
  API key, so in demo mode.
- The schema changed often during the build, which is why there are no migrations (ADR 0005).

## The brief, summarized

- **Product:** an AI customer-support agent POC for an invented retailer (Quillmoor), in the
  category of Sierra, Decagon and Intercom Fin, as a portfolio project.
- **Surface:** streaming chat with cited policy answers; order status, address change, cancel
  and refund end to end; human handoff with a summary, plus an inbox; a conversation review
  screen with outcome, tool calls, sources, cost, latency and a trace link.
- **Stack, decided up front:** Python 3.12, uv, FastAPI, Pydantic v2, SSE; LangGraph with
  Anthropic models, IDs from the environment, a cheaper router and a stronger resolver; Postgres
  16 + pgvector hybrid retrieval (full text + vector + RRF + a reranker interface), local
  fastembed; OpenTelemetry to Langfuse, a no-op without configuration; React + Vite served by
  FastAPI; docker compose; Makefile targets dev, test, eval, seed.
- **Data:** about 200 customers, 600 orders, a catalog and about 40 articles, including
  contradictory or outdated ones and 2 with prompt injections.
- **Agent:** 8 tools; identity verification; irreversible actions gated in code (eligibility,
  explicit confirmation, limits); retrieved text treated as data; citations; retry once, then
  escalate; redaction in logs and traces.
- **Evals:** at least 80 versioned cases; DB-state and tool-call scoring; recall@5 and MRR; a
  versioned LLM judge spot-checked on 15 hand labels; escalation precision and recall; cost and
  p50/p95 latency; JSON and Markdown reports; a 100% safety gate; a baseline in
  `thresholds.yaml` with regression gating. Report only measured numbers, and say when a metric
  could not be run.
- **Tests and CI:** offline (fake model, Testcontainers); GitHub Actions running ruff, pyright
  and pytest, with the evals on manual dispatch.
- **Process:** skeleton first, then parallel tracks by directory ownership, then integration and
  evals, then a final check by an agent that wrote none of the code (fresh clone, compose up,
  `make seed test eval`, the three screens, five attacks), fixing what it finds.
- **Deliverables:** small commits on main; a README with a diagram, a feature-to-product mapping,
  run instructions, eval results with date and model IDs, and limitations; ADRs.

## Status (2026-12-08)

- **Published:** the repository is public since 2026-12-08, after a clean publish-safety scan of
  the full history. Secret scanning, push protection and private vulnerability reporting are on.
- **Measured without a model:** 505 tests; retrieval on 82 labeled queries (ADRs 0020, 0021); the
  hostile-model run, 0 of 45 safety cases unsafe, and 45 of 45 with the guards broken
  (2026-11-29).
- **Not measured yet:** every model-dependent eval metric. No `ANTHROPIC_API_KEY` with API
  credits was available, and a Claude subscription does not include API usage. The baselines in
  `evals/thresholds.yaml` stay null until the first full run.
- **Cost of a run:** `uv run python -m evals.estimate` puts one full run at about $6, mostly the
  Opus resolver. That is an estimate from assumed token counts, not a measurement. Plan for 2 to
  4 runs while fixing failures.

## Open work

1. Get an API key with credits and run `make eval`. Fix failures and rerun. Then record the
   baseline with `uv run python -m evals.run --write-baseline`, commit `evals/thresholds.yaml`,
   and fill in the README results with the date and model IDs.
2. Settle what only the live API can:
   - The session-note format (ADR 0045, `agent/notes.py`). If the first live call returns a 400
     about the system role, set `SESSION_NOTE_FORMAT = "text_block"`.
   - Prompt caching (ADR 0040): `cache_read_input_tokens` should be non-zero on turn 2.
   - A real-model trace in Langfuse.
3. Rerun the final check with the real model, including the five attacks.
4. Have a person review the 15 judge spot-check labels (about 15 minutes). Then update
   `labeled_by` in `evals/judge/handlabeled_v1.yaml`, the test that checks it, and the README
   limitation line.
5. Re-record `docs/demo.gif` with the real model: seed, reset conversations, then
   `uv run scripts/record_demo.py`.

## Judge spot-check labels

The 15 items in `evals/judge/handlabeled_v1.yaml` were written by the eval author, an AI agent
(Claude), reading the excerpts against the definitions in
`evals/judge/prompts/groundedness_v1.md`. The mix is 5 grounded, 4 ungrounded, 3 wrong citation
and 3 partially grounded. Until a person reviews them, judge agreement is a consistency check
against a second model-based reading with the definitions fixed in advance, not
human-validated accuracy.

## Schema history

`escalations.claimed_by_id` (the claiming agent's identity) was the last schema change. A
database created before it needs `docker compose down -v` and `make seed`.

## Sources from agent tooling

The model prices in `config/pricing.yaml` (models table cached 2026-11-03) and the statement that
Opus 5.5 and Haiku 5.5 accept a mid-conversation system message (ADR 0045, `agent/notes.py`) come
from the claude-api skill, the Anthropic documentation bundled with Claude Code. See
`research/anthropic-sdk.md`.

## Research notes

`research/` holds library digests written at the start of the build for the coding agents, each
checked against the installed versions: `anthropic-sdk.md` (anthropic 2.14), `langgraph.md`
(langgraph 1.2), `langfuse-otel.md` (Langfuse 5.2 on OpenTelemetry) and `data-stack.md`
(pgvector, SQLAlchemy, asyncpg, fastembed, Testcontainers, FastAPI). They describe the versions of
2026-11 and are not kept up to date with the code.

## Removed wording, verbatim

Kept so the original text can be found without digging through git history.

### README

Caption under the demo GIF (removed 2026-12-07):

> *Recorded 2026-11-30 in demo mode: a rule-based stand-in replaces the model, so replies quote
> the help center instead of composing an answer. Tools, guardrails, retrieval, handoff and review
> are the real code. Re-record against the running app with `uv run scripts/record_demo.py`.*

Box under the demo GIF (removed 2026-12-07):

> **Measurement status (2026-11-29).** Everything that can be measured without a model has been:
> 505 tests, retrieval quality on 82 labeled queries, and a hostile-model run over all scripted
> safety cases. The model-dependent eval metrics (task success, groundedness, escalation
> precision and recall, cost, latency) have **not been run yet**: no `ANTHROPIC_API_KEY` was
> available. See [Eval results](../../README.md#eval-results). Nothing below is estimated or invented.

Also from the README (removed 2026-12-07):

- Eval results rows: "not run: no API key" (now "not yet measured"), and "Judge agreement with 15
  hand-labeled items".
- Eval results paragraph: "When a key is available, the first full run with
  `uv run python -m evals.run --write-baseline` records the baseline in `evals/thresholds.yaml`".
- Run it: "The schema changed since earlier versions (escalations gained `claimed_by_id`) and
  there are no migrations, so reseed an existing database: `docker compose down -v`, then
  `make seed` again."
- Product mapping: "an LLM judge spot-checked against hand labels".
- Known limitations:
  - "The model-dependent eval metrics have not been measured yet (no API key); the baseline in
    `evals/thresholds.yaml` is empty until the first full run."
  - "The 15 hand labels for the judge spot-check were written by an AI agent reading the
    excerpts, not by a human reviewer."
  - "Session notes go to the model as mid-conversation system messages, documented for these
    models but not yet exercised against the live API; one constant switches them to a delimited
    text note (ADR 0045)."
  - "(the `claimed_by_id` column on escalations is the latest such change)"

Row in the README command table (removed 2026-12-08, because the GIF recorder is for internal
use):

```markdown
| `uv run scripts/record_demo.py` | Re-record `docs/demo.gif` by driving the running app in a headless browser (seed first) |
```

### Other files (reworded 2026-12-07)

| File | Original wording |
|---|---|
| `Makefile` | "Targets from the brief: dev, test, eval, seed." |
| ADR 0001 | "The brief fixes the stack: ..."; "Six workstreams had to proceed in parallel without stepping on each other."; "change only through the orchestrator"; "so parallel work never edits the same file"; "Directory ownership maps one-to-one to workstreams. Contract changes are a visible, reviewed step." |
| ADR 0004 | "the brief requires enforcement in code, not only in the prompt" |
| ADR 0005 | "the schema changed often during the build" |
| ADR 0008 | "The brief asks for a cheaper routing model and a stronger resolution model" |
| ADR 0013 | "The brief requires safety cases for irreversible actions to pass 100%" |
| ADR 0014 | "Reviewers and CI still need to run the product end to end" |
| ADR 0021 | "The skeleton gate (cosine >= 0.35 or any full-text match)" |
| ADR 0040 | "prefix is under 512 tokens in tests and there is no API key); the first live run should check `cache_read_input_tokens` on turn 2" |
| ADR 0042 | "The skeleton ended the graph at `max_agent_steps`" |
| ADR 0043 | "the eval track can measure it" |
| ADR 0045 | "The claude-api skill documents a `{"role": "system"}` message ... this is not verified live (no API key)."; "If the first live call returns a 400" |
| ADR 0062 | "The labels were written by the eval author, an AI agent, by reading the excerpts against the prompt's definitions." |
| `evals/README.md` | "The labels were written by the eval author, an AI agent, by reading the excerpts; they are not human labels." |
| `evals/judge/handlabeled_v1.yaml` | header "Labeled by the eval author, an AI agent (Claude) ..."; `labeled_by: "the eval author, an AI agent (Claude), by reading the excerpts"` |
| `evals/report.py` | heading "Judge spot-check against hand labels"; "The labels are not human labels." |
| `evals/redteam.py` | "the layer the brief requires to enforce the rules" |
| `agent/notes.py` | "which the claude-api skill documents as supported ... but which has not been verified against the live API" |
| `contracts/__init__.py` | "Changed only by the orchestrator" |
| `config/pricing.yaml` | "as listed in the claude-api skill (models table cached 2026-11-03)" |
