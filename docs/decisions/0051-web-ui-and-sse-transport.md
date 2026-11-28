# 0051 Web UI, SSE transport and dev server

Status: accepted

## Context

The UI needs streaming chat over a POST, which rules out `EventSource` (GET only). It must
run without an Anthropic key for demos, and without a UI framework beyond React.

## Decision

- React 19 + Vite, hash routing, plain CSS, no runtime dependencies besides React. API types
  are handwritten in `web/src/api/types.ts`.
- Chat streams with `fetch` + `ReadableStream`, parsing `event:` / `data:` frames in
  `web/src/api/client.ts`. After every turn the UI re-reads the stored messages, so the server
  stays the source of truth (ids, citations, pending actions).
- Human replies arrive by polling `GET /conversations/{id}/messages?after_id=` every 2.5 s
  while the status is `awaiting_human` or `human_active`. Simple and robust; no second
  streaming channel.
- Checks that must produce a plain HTTP status (closed conversation, reply in progress, not
  your conversation) run in a FastAPI dependency. Raising inside the SSE generator after the
  stream started cannot change the status code.
- The inbox, review and article endpoints live in separate routers; inbox and review require
  `require_agent`. Two demo sessions (customer, agent) are kept in separate localStorage keys.
- `api/devserver.py` runs the real stack with a rule-based `FakeChatModel` script so the UI is
  demoable offline.

## Consequences

- Polling adds up to 2.5 s latency to human replies, acceptable for a handoff chat.
- Pricing is keyed by model id, so the dev server's fake model ids show cost as "n/a".
- Guest conversations are reachable by their unguessable id only (existing behaviour).
