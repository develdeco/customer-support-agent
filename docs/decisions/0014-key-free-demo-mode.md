# 0014 A key-free demo mode with a visible banner

Status: accepted

## Context
ADR 0012 makes the API refuse to start without model configuration. Anyone trying the product,
and CI, still need to run it end to end (compose, seed, the three screens) without an Anthropic key.

## Decision
`LLM_PROVIDER=demo` swaps only the chat model for a rule-based stand-in
(`support_agent.agent.demo`) behind the same `ChatModel` seam; tools, guardrails, retrieval,
persistence, SSE, inbox and review are the real code. `/api/health` reports the mode and the UI
shows a banner saying replies come from a stand-in. The default stays `anthropic`, so a missing
key still fails fast.

## Consequences
`LLM_PROVIDER=demo docker compose up` works on a fresh clone. Nothing measured in demo mode is
reported as agent quality: `evals.run` exits 2 unless `LLM_PROVIDER=anthropic`, and
`make redteam` is the key-free safety run. The stand-in never shows model-facing tool text to a
customer; non-ok tool results map to fixed customer sentences.
