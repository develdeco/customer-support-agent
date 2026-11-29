# 0041 - Router and the explicit human handoff path

Status: accepted

## Context
The router (Haiku, structured output) was computed but unused. P-HUMAN says the customer can ask
for a human at any time. The router is advisory and must never block resolution.

## Decision
- `route` returns `intent` and `wants_human`. When `wants_human` is true (or intent is
  `human_handoff`) the graph goes to a `handoff` node instead of `resolve`: a `summarize` model
  call (router model, plain text, transcript rendered as text so no tools or thinking blocks are
  needed) writes the summary, then `escalate_to_human` runs through the executor (recorded as a
  normal tool call, traced, `tool_started` / `tool_finished` events), then a fixed short reply is
  streamed. No resolver call. A failed summary falls back to a deterministic summary.
- The router sees the latest customer message and the previous assistant message (so "yes" and
  "no" classify), never the note. Any router failure or unparseable output leaves `intent=None`
  and goes to `resolve`.
- If the escalate tool itself fails nothing is claimed: control returns to `resolve`.

## Consequences
- A false positive from the router escalates a conversation that the agent could have handled;
  the router prompt says frustration alone is not a request.
- The handoff transcript is text only (user, note, assistant); the escalation lives in
  `tool_calls` and `escalations`, and the conversation leaves ACTIVE so it is never replayed.
