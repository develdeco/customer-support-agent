# Tracing, redaction and CI

## What is traced

Each customer turn is one Langfuse trace named `chat_turn` (session id = conversation id,
user id = customer id as a string). Child observations by kind: `generation` (model, token usage
incl. cache read/write, cost), `tool`, `retriever`, `guardrail`. Code: `src/support_agent/observability/`.

- `redact.py`: `redact(text)` / `redact_obj(obj)`. Emails, US street addresses (pattern plus the
  fixture addresses), card numbers, last-4 fragments, CVV codes and US phones become
  `[EMAIL]`, `[ADDRESS]`, `[CARD]`, `[CARD_LAST4]`, `[CVV]`, `[PHONE]`. Order numbers, KB ids,
  SKUs, money and dates are untouched. Long digit runs that look like a card or phone number are
  masked even when harmless; over-redaction is the safe direction and is left as is.
- `langfuse_tracer.py`: `LangfuseTracer`. Two redaction layers: the SDK `mask` hook (all input,
  output, metadata) and `mask_otel_spans` (every string attribute, fail closed). Span events are
  not maskable by the SDK, so errors are reported as an exception type name only.
- `logging.py`: `configure_logging(level)` adds a redaction filter to root and uvicorn handlers and
  quiets the Langfuse "no keys" warnings. The filter redacts the message and string args in
  place and keeps the args shape, so uvicorn's access formatter still works.
- `tracing.py`: `build_tracer(settings)` returns `LangfuseTracer` when public key, secret key and
  base URL are all set, else `NoopTracer`. It never raises. Tracing failures never affect requests.

`trace_url(trace_id)` is `{LANGFUSE_BASE_URL}/project/{LANGFUSE_PROJECT_ID}/traces/{trace_id}`
(None unless both are set). No API call is made on the request path.

## Environment

```
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_BASE_URL=http://localhost:3000
LANGFUSE_PROJECT_ID=quillmoor-support
```

### Local Langfuse (no paid service)

```
docker compose -f compose.yaml -f compose.langfuse.yaml up -d
```

Open http://localhost:3000. First start takes a couple of minutes (migrations). Headless init
creates these throwaway local-only values:

| Item | Value |
|---|---|
| Login | admin@example.com / local-admin-password |
| Project id | quillmoor-support |
| Public key | pk-lf-local-quillmoor |
| Secret key | sk-lf-local-quillmoor |

Use them as the four env values above. Stop with `... stop`; wipe data with `... down -v`.
Smoke test: `uv run python scripts/send_test_trace.py` sends a trace and reads it back through the
Langfuse API. Verified against Langfuse 3.227.1: the trace, a generation with usage
(input, output, cache_read_input_tokens) and cost, and redacted input all arrived. It needs a few
GB of RAM; images are pulled from Docker Hub (`LANGFUSE_IMAGE_TAG` overrides the tag).

Hosted alternative: a free Langfuse Cloud project (own keys; EU `https://cloud.langfuse.com`).

## CI

- `.github/workflows/ci.yml` (push, pull_request): `python` job (uv sync --frozen, ruff check,
  ruff format --check, pyright, pytest with Testcontainers), `web` job (Node 24, npm ci, lint,
  build), `text` job (`scripts/check_text.py`).
- `scripts/check_text.py`: fails on em dashes, Windows home paths and non-example emails in
  tracked text files (uv.lock and package-lock.json excluded).
- `.github/workflows/eval.yml` (manual only): skips with a notice when the `ANTHROPIC_API_KEY`
  secret is absent; otherwise runs a pgvector service with a `support_eval` database, seeds,
  runs `python -m evals.run`, uploads `evals/reports`. Model ids come from repository variables
  `ROUTER_MODEL`, `RESOLVER_MODEL`, `JUDGE_MODEL`, `SIMULATOR_MODEL`.
