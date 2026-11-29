# 0071 Tracing never affects requests

## Status
accepted

## Context
Langfuse can be unreachable, misconfigured or buggy. The agent must answer customers regardless.

## Decision
`build_tracer` returns `NoopTracer` unless public key, secret key and base URL are all set, and
falls back to it on any construction error. Every SDK call in `LangfuseTracer` is wrapped; the
caller's own exceptions pass through unchanged. Export runs on the SDK background thread.
`trace_url` is built from config (`LANGFUSE_BASE_URL`, `LANGFUSE_PROJECT_ID`), never from the
blocking `get_trace_url` API call. `flush` is called at shutdown and by eval runs, not per request.

## Consequences
- Setting a wrong key silently yields missing traces (a debug log, plus the SDK's own export
  warnings) rather than errors.
- The project id must be configured explicitly; the local compose file makes it deterministic.
