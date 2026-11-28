# 0003 Stateless graph per turn; Postgres is the conversation memory

Status: accepted

## Context
Conversations must survive restarts, be reviewable (tool calls, retrievals, cost, latency per
turn) and hand off to humans who reply in the same thread. A LangGraph checkpointer would keep
a second copy of the state in its own format.

## Decision
The graph is compiled without a checkpointer and invoked once per customer turn with the stored
transcript as input. The runner persists each turn atomically: the Anthropic messages it
appended, tool calls, retrievals, usage, cost, latency, trace id and the conversation's
security state (`SessionState`). Pending confirmations live in that state, not in a graph
interrupt.

## Consequences
One source of truth that the review UI and evals query directly. No LangGraph interrupt or
resume; confirmation is a normal next turn, which is also how a real customer behaves.
