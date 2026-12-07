# 0040 - Stable cached prefix, and a final call that cannot use tools

Status: accepted

## Context
Prompt caching renders `tools -> system -> messages`; preserved thinking (Opus 5.5) requires
`system`, `tools` and all earlier messages to be byte-identical to when a thinking block was
produced (docs/inside-notes/research/anthropic-sdk.md sections 3, 5, 8). Forced `tool_choice` (any/tool) is
a 400 on Opus 5.5, but `{"type": "none"}` is allowed. `ModelCall` has no `tool_choice` field.

## Decision
- `RESOLVER_SYSTEM` holds no per-customer or time-dependent text; per-turn facts travel as session
  notes after the customer message (ADR 0045). Tool definitions are fetched once per turn from
  the executor and sent unchanged on every resolve call; they never vary by intent.
- History is append-only. Assistant content (thinking blocks included) is stored and replayed
  verbatim; the router and summarizer get plain text, never the resolver history.
- The step-cap call keeps the full tool list and sends `tool_choice={"type": "none"}`. Until the
  contract grows the field, `agent/models.py` defines `ResolveCall(ModelCall)` with `tool_choice`
  and `AnthropicChatModel` forwards it (request in docs/requests/agent.md).

## Consequences
- Tests assert identical system and tools across calls and turns, prefix-stable messages, and an
  exact replay of the previous turn's stored transcript.
- Cache hits and thinking binding are not verifiable offline (the prefix is under 512 tokens in
  tests, which make no API calls); a live run shows them as `cache_read_input_tokens` on turn 2.
- Editing `RESOLVER_SYSTEM` or the tool definitions invalidates caches of running conversations.
