# 0043 - Model failures and tool failures

Status: accepted

## Context
`ModelError` arrives after the SDK's own retries. A tool with status `error` failed after the
executor's retry and changed nothing. The reply must never claim success.

## Decision
- Model errors: the graph retries a failed model call once, only if the error is retryable and no
  text reached the customer yet (a retry would duplicate streamed text). Otherwise the turn ends
  with the fallback reply, a `TurnError` event, then `TurnDone` (always last). Work done before
  the error stays in the stored transcript. If an irreversible tool already succeeded this turn
  the fallback says the outcome cannot be confirmed instead of "nothing was changed".
- Tool failures: a single error is left to the model (the prompt requires it to say nothing was
  changed and to offer a retry or a handoff). Deterministic auto-escalation triggers when two
  irreversible-tool calls in a row, counting across turns of the conversation, come back
  `error` (a non-error irreversible result resets the streak). The graph then runs the handoff
  path with reason `tool_failure` and the fixed "nothing was changed" reply.
- An executor that raises becomes an error result instead of failing the turn.

## Consequences
- One transient fault costs a retry offer, a persistent outage costs a human handoff after two
  attempts. The threshold is `AUTO_ESCALATE_AFTER_FAILURES` (graph.py); the eval track can
  measure it.
