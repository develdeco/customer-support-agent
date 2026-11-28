# 0007 Native FastAPI SSE for streaming turns

Status: accepted

## Context
FastAPI 0.165 ships `fastapi.sse.EventSourceResponse` with keepalive pings.

## Decision
`POST /api/conversations/{id}/messages` streams typed agent events (`text_delta`,
`tool_started`, `tool_finished`, `action_proposed`, `escalated`, `done`, `error`) as SSE. The
web client reads the POST response stream directly. `done` carries the guard-checked final
text, which is authoritative over the streamed deltas.

## Consequences
No extra dependency (sse-starlette was removed). If a guard rewrites a reply, the customer
briefly saw the streamed draft before it was replaced; acceptable for a POC and listed as a
known limitation.
