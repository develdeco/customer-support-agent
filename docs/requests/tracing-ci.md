# Requests from the tracing + CI track

Nothing blocks this track; these are activation steps for the integrator.

## 1. Wire logging (src/support_agent/cli.py and the app factory)

Call once at process start, before serving:

```python
from support_agent.observability.logging import configure_logging

configure_logging("INFO")  # in cli.main() and in api/app.py create_app()
```

Why: installs the redaction filter on root and uvicorn handlers and silences Langfuse no-key
warnings. It is idempotent.

## 2. Shut the tracer down with the app (src/support_agent/wiring.py close hook)

`build_tracer()` returns an object with `flush()` (contract) and, for both `LangfuseTracer` and
`NoopTracer`, `shutdown()`. In the lifespan teardown, after the existing `tracer.flush()`:

```python
await asyncio.to_thread(getattr(tracer, "shutdown", lambda: None))
```

Why: stops the exporter thread cleanly. Optional; `flush()` alone already sends pending spans.

## 3. Optional: Makefile target and pyright coverage of scripts

```diff
+check-text:
+	uv run python scripts/check_text.py
```

and add `"scripts"` to `[tool.pyright] include` in pyproject.toml.

## 4. Eval workflow environment

`.github/workflows/eval.yml` reads repository variables `ROUTER_MODEL`, `RESOLVER_MODEL`,
`JUDGE_MODEL`, `SIMULATOR_MODEL` and the secret `ANTHROPIC_API_KEY`. It seeds with
`uv run support-agent seed` against the `support_eval` database and expects `python -m evals.run`
to write reports to `evals/reports`. If the evals track uses another entry point or env names,
adjust the workflow.

## 5. Callers of the tracer

Callers pass raw data; do not pre-redact. Do not put user text in span `name`. Generation spans
should call `set_usage(model=..., usage=..., cost_usd=...)`; `turn(...).trace_id` is the id to
persist and to pass to `trace_url`.
