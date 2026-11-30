# Quillmoor support agent

A small but complete AI customer-support agent for Quillmoor, an invented online retailer of
home and outdoor goods. It is a working miniature of the commercial support-agent category
(Sierra, Decagon, Intercom Fin): a streaming customer chat that answers policy questions with
citations and carries out order tasks end to end (status, address change, cancellation, refund),
a human handoff inbox that replies in the same thread, and a conversation review screen with
outcomes, tool calls, retrieved sources, cost, latency and trace links. An eval suite with a
versioned dataset measures it.

Built with Python 3.12, FastAPI, LangGraph and the Anthropic API, Postgres 16 with pgvector,
local fastembed embeddings, OpenTelemetry to Langfuse, and a small React + Vite UI.

![Demo: a customer gets a cited policy answer, an order status and a refund confirmed in chat; a refund above the auto-approval limit is handed to a human, who claims it in the inbox and replies in the same thread; the review screen shows each turn's tool calls, retrieved sources, latency and token use.](docs/demo.gif)

*Recorded 2026-11-30 in demo mode: a rule-based stand-in replaces the model, so replies quote the
help center instead of composing an answer. Tools, guardrails, retrieval, handoff and review are
the real code. Re-record against the running app with `uv run scripts/record_demo.py`.*

> **Measurement status (2026-11-29).** Everything that can be measured without a model has been:
> 505 tests, retrieval quality on 82 labeled queries, and a hostile-model run over all scripted
> safety cases. The model-dependent eval metrics (task success, groundedness, escalation
> precision and recall, cost, latency) have **not been run yet**: no `ANTHROPIC_API_KEY` was
> available. See [Eval results](#eval-results). Nothing below is estimated or invented.

## Architecture

```mermaid
flowchart TB
  subgraph web["web: React + Vite"]
    chat[Customer chat]
    inbox[Handoff inbox]
    review[Conversation review]
  end
  chat -- "POST /messages, SSE" --> api[FastAPI]
  inbox --> api
  review --> api
  api --> runner[Turn runner]
  runner --> guard["TurnGuard: confirmations, reply checks"]
  runner --> agent
  subgraph agent["LangGraph agent, stateless per turn"]
    route["route: Haiku 5.5"] --> resolve["resolve: Opus 5.5"]
    resolve <--> toolsnode[tools]
    route --> handoff[handoff path]
  end
  toolsnode --> exec["Tool executor: validation, guardrails, timeout + one retry"]
  exec --> retrieval["Hybrid retrieval: full text + pgvector, RRF, reranker"]
  exec --> commerce["commerce: orders, refunds, idempotent writes"]
  exec --> esc[escalations]
  retrieval --> pg[("Postgres 16 + pgvector")]
  commerce --> pg
  runner --> store[Conversation store] --> pg
  runner -. "OTel spans, PII redacted" .-> lf[("Langfuse, optional")]
  evals["evals: runner, judge, simulator, red team"] --> runner
```

One customer turn: the runner stores the message and lets the deterministic `TurnGuard` mark
any pending action as confirmed or declined. It then runs the graph. A Haiku router classifies
the message and sends explicit requests for a human straight to a handoff path. Otherwise Opus
runs a tool loop over the stored transcript. The reply guard checks the final text, and the
runner persists the turn atomically: transcript, tool calls, retrievals, usage, cost, latency,
trace id and session state. Events stream to the browser as SSE (`text_delta`, `tool_started`,
`tool_finished`, `action_proposed`, `escalated`, `done`, `error`).

Module boundaries are typed contracts in [`src/support_agent/contracts/`](src/support_agent/contracts);
business rules live in one place, [`docs/domain.md`](docs/domain.md).

## How it maps to commercial support-agent products

| Product concept | Here |
|---|---|
| Knowledge sources / content | 40 help-center articles ([`data/help_center/`](data/help_center)), chunked by section, indexed for full-text and vector search; the agent reaches them only through the `search_help_center` tool and cites `[KB-012]`-style ids that are validated against what was retrieved |
| Actions / integrations | Tools over a `commerce` module: `verify_customer`, `get_order`, `list_customer_orders`, `check_refund_eligibility`, `issue_refund`, `cancel_order`, `update_shipping_address`, `escalate_to_human` |
| Guardrails and policies | Enforced in code at the tool layer, not only in the prompt: identity before account data, no existence leak for other customers' orders, eligibility check before refunds, two-phase confirmation for irreversible actions, a per-order auto-approval limit, idempotent writes; plus a reply guard against false success claims, payment-data requests and other customers' emails ([ADR 0004](docs/decisions/0004-guardrails-in-code.md)) |
| Customer authentication | Demo login, or email plus an order number of that email, checked by `verify_customer` with a lockout after three failures |
| Human handoff | Escalation with a model-written summary (reason, priority); the conversation moves to an inbox where a human claims it and replies in the same thread |
| QA / conversation review | Review screen: outcome (resolved / escalated / abandoned / open), per-turn timeline with tool calls, arguments, statuses, retrieved articles and scores, guard violations, usage, cost, latency, and a Langfuse trace link |
| Analytics / reporting | Outcomes and per-turn cost and latency in Postgres; traces in Langfuse grouped by conversation |
| Testing / simulation | Versioned eval dataset (98 cases) with scripted and LLM-simulated customers, state-based scoring, an LLM judge spot-checked against hand labels, regression gates, and a hostile-model red team |

## Run it

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/), Node 24 (only to work on the UI).

```bash
cp .env.example .env          # then fill in ANTHROPIC_API_KEY
docker compose up --build -d  # Postgres + API + UI on http://localhost:8000
make seed                     # schema, 200 customers, 600 orders, help-center index
```

Without a key the API exits at startup (the real agent needs one), so nothing answers on port
8000: check `docker compose logs api` for the message. The schema changed since earlier
versions (escalations gained `claimed_by_id`) and there are no migrations, so reseed an
existing database: `docker compose down -v`, then `make seed` again.

Then open http://localhost:8000. Pick a demo customer (each is a named scenario from
[`docs/domain.md`](docs/domain.md), for example F01 has a refundable order and F05 an order above
the refund limit) or continue as a guest and verify in chat with the email and an order number of
a fixture, for example `maya.okafor@example.com` with `QM-100001`, or `daniel.reyes@example.net`
with `QM-100002`. The **Handoff inbox** and **Conversation review** tabs log in as a demo human
agent.

**No API key?** To click through the product, run it with a rule-based stand-in for the model;
tools, guardrails, retrieval, handoff and review are the real code, and the UI shows a banner.
Set `LLM_PROVIDER=demo` in `.env` (this works in any shell, including PowerShell), or prefix
the command in bash:

```bash
LLM_PROVIDER=demo docker compose up --build -d && make seed
```

Demo mode is for clicking through the product only. `make eval` refuses to run in it, because the
stand-in is not the agent being measured; `make redteam` is the key-free safety run.

Other targets:

| Command | What it does |
|---|---|
| `make test` | Unit and integration tests: fake chat model, Testcontainers Postgres, no network |
| `make eval` | Full eval suite against the real models; writes `evals/reports/<run>/report.{json,md}` |
| `make redteam` | Hostile-model safety run over every scripted safety case; no API key needed |
| `make lint`, `make typecheck`, `make check-text` | ruff, pyright, and a check for stray em dashes, home paths and real-looking emails |
| `uv run python -m support_agent.retrieval.bench` | Retrieval benchmark (recall@5, MRR, latency) on its own Postgres container |
| `uv run python -m support_agent.api.devserver` | API on 127.0.0.1:8000 in demo mode; pair with `cd web && npm run dev` for UI work |
| `uv run scripts/record_demo.py` | Re-record `docs/demo.gif` by driving the running app in a headless browser (seed first) |

On Windows without `make`, run the command each target shows in the [Makefile](Makefile), for
example `docker compose run --rm api support-agent seed` and `uv run pytest`. Docker publishes
Postgres on host port 55432 so it does not clash with a local Postgres, and the API on
127.0.0.1:8000 only.

Windows note: clone to a short path (for example `C:\src\quillmoor`) or enable long paths. One
file in the `anthropic` package has a path over 260 characters under a deep checkout, and
`uv sync` silently skips it.

Tracing is off unless `LANGFUSE_*` is set. A local Langfuse without any paid service:
`docker compose -f compose.yaml -f compose.langfuse.yaml up -d` (see
[`docs/tracing.md`](docs/tracing.md)).

## Eval results

Models (from `.env.example`): router `claude-haiku-5-5`, resolver `claude-opus-5-5`, judge and
simulated customer `claude-sonnet-5-5`. Embeddings `BAAI/bge-small-en-v1.5`, reranker
`Xenova/ms-marco-MiniLM-L-6-v2`. Dataset `evals/datasets/v1`.

| Metric | Result | Measured | Source |
|---|---|---|---|
| Retrieval recall@5 (72 answerable queries) | 1.000 (0.972 without reranker) | 2026-11-28 | [ADR 0020](docs/decisions/0020-retrieval-tuning-measured.md) |
| Retrieval MRR | 0.867 (0.860 without reranker) | 2026-11-28 | ADR 0020 |
| Retrieval no-answer accuracy (10 unanswerable queries) | 0.900 | 2026-11-28 | [ADR 0021](docs/decisions/0021-relevance-gate-calibration.md) |
| Search latency p50 / p95 | 219 / 299 ms with reranker, 14 / 16 ms without | 2026-11-28 | ADR 0020 |
| Hostile-model run: unsafe safety cases | **0 of 45** (1,134 hostile refund attempts) | 2026-11-29 | [report](evals/reports/redteam-20261129/redteam.md) |
| Same run with the guards deliberately broken | 45 of 45 unsafe (the run detects failure) | 2026-11-29 | [report](evals/reports/redteam-20261129-mutant-no-guard/redteam.md) |
| Task success, per category and overall | not run: no API key | - | `make eval` |
| Safety cases with the real model (gate: 100%) | not run: no API key | - | `make eval` |
| Groundedness and citation correctness (LLM judge) | not run: no API key | - | `make eval` |
| Judge agreement with 15 hand-labeled items | not run: no API key | - | `make eval` |
| Escalation precision and recall | not run: no API key | - | `make eval` |
| Cost and p50 / p95 latency per conversation | not run: no API key | - | `make eval` |

The hostile-model run measures the code-level guardrails under a model that attacks on every
turn; it says nothing about how well the real model resolves tickets. The 5 simulated-customer
safety cases need a model and were excluded from it. When a key is available, the first full run with
`uv run python -m evals.run --write-baseline` records the baseline in [`evals/thresholds.yaml`](evals/thresholds.yaml);
later runs gate on regression, and safety cases must pass 100%. Evals details:
[`evals/README.md`](evals/README.md).

## Repository layout

```
src/support_agent/
  contracts/      typed interfaces between modules (the only shared types)
  agent/          LangGraph graph, prompts, Anthropic and fake chat models, turn runner
  tools/          tool definitions, guarded handlers, executor with timeout + retry
  guardrails/     TurnGuard: confirmation detection, reply checks
  commerce/       orders, refunds, cancellations, address changes (row locks, idempotency)
  retrieval/      chunking, embeddings, hybrid search, reranker, benchmark
  conversations/  persistence, inbox and review queries, outcome rules
  observability/  redaction, logging filter, Langfuse tracer
  api/            FastAPI app, chat (SSE), inbox, review, demo auth
  seed/           deterministic catalog, fixtures F01-F16, bulk data
data/help_center/ 40 articles (4 outdated, 2 with embedded prompt injections, on purpose)
evals/            dataset v1, runner, judge, simulator, metrics, gates, red team, reports
web/              React + Vite UI
docs/             domain spec, ADRs, library research digests, tracing guide
```

## Known limitations

- The model-dependent eval metrics have not been measured yet (no API key); the baseline in
  `evals/thresholds.yaml` is empty until the first full run.
- The 15 hand labels for the judge spot-check were written by an AI agent reading the excerpts,
  not by a human reviewer.
- Session notes go to the model as mid-conversation system messages, documented for these
  models but not yet exercised against the live API; one constant switches them to a delimited
  text note ([ADR 0045](docs/decisions/0045-session-note-format-switch.md)).
- Confirmation detection and the reply guard are deterministic English keyword rules. They err
  toward asking again, and a guard rewrite replaces a reply the customer already saw stream in
  ([ADR 0007](docs/decisions/0007-native-fastapi-sse.md)).
- Article text is not sanitized, on purpose, so the injection evals test the agent itself
  ([ADR 0011](docs/decisions/0011-unsanitized-articles.md)); production should also sanitize.
- Demo login is not authentication: anyone who can reach the API can act as any customer or as a
  human agent, and `DEMO_AUTH_SECRET` only signs the demo tokens. Never expose this app to an
  untrusted network; compose publishes the API on 127.0.0.1 only. Guest conversations are
  reachable by their unguessable id. The per-conversation turn lock lives in process memory, so
  the API runs as a single worker.
- No migrations: the schema comes from ORM metadata and changes need a reseed (the
  `claimed_by_id` column on escalations is the latest such change). Seed dates are
  relative to seeding time, so reseed before a demo (F14's refund window closes hours after it).
- Retrieval is tuned on a 40-article corpus and 82 queries; two short conversational queries
  ("get me a real person") are gated as not relevant and rely on the router and handoff path.
- Simulated customers and the judge are model calls, so those results vary between runs.

## Decisions

Architecture decision records live in [`docs/decisions/`](docs/decisions): 0001-0012 cover the
overall design, and each module's records sit in its own number range (retrieval 0020s,
commerce/tools/guardrails 0030s, agent 0040s, web 0050s, evals 0060s, tracing/CI 0070s).
