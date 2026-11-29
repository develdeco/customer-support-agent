# Requests from the commerce-tools track

No contract, config, dependency or wiring change is required: `build_tool_executor` and
`build_guard` keep their signatures, so the new behavior activates as soon as this branch merges.

Optional, for the agent track:

1. System prompt: tell the model that after `needs_confirmation` it must ask the customer and
   wait; call the same tool again with the same arguments only after a system note says the
   customer confirmed; and call `escalate_to_human` on `requires_human`. The tool messages
   already say this; the prompt should agree.
2. The runner already passes `ConfirmationUpdate.note_for_model` and the proposed-action list
   into the session note; no change needed.
