# 0042 - Loop robustness: step cap, refusal, max_tokens, pause_turn

Status: accepted

## Context
The skeleton ended the graph at `max_agent_steps` with an unanswered tool_use (invalid stored
transcript, nothing for the customer) and ignored `stop_reason`.

## Decision
- Tool calls of one assistant message run one at a time in the model's order (verify before
  act); every tool_use gets a tool_result in one user message.
- At the cap the pending tool calls are still executed and answered, then one `finalize` call
  with `tool_choice none` (ADR 0040). If the model calls a tool anyway the calls are answered
  "not run" and the reply is a fixed safe one.
- `refusal`: partial content is discarded (not replayable); the stored assistant message is a
  fixed customer-safe reply that offers a human. No tool runs.
- `max_tokens`: a message containing tool_use is never executed (input may be truncated); each
  call is answered with an error result and the loop continues within the cap. A truncated text
  reply is cut at the last sentence and marked as cut short.
- `pause_turn`: the partial assistant turn is replayed and the call repeated, within the cap.
- An empty assistant content list is replaced by a safe text block (an empty turn cannot replay).

## Consequences
- Worst case is `max_agent_steps + 1` resolve calls per turn. The transcript is valid on every
  path (`close_transcript` in the runner is the last line of defence for unexpected exceptions).
