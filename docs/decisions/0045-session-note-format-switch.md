# 0045 - Session note as a mid-conversation system message, with a one-constant fallback

Status: accepted

## Context
Per-turn facts (verified or not, pending confirmations, the customer's button click) must reach
the model without touching the cached system prompt. The claude-api skill documents a
`{"role": "system"}` message after the user message as supported on Opus 5.5 and Haiku 5.5; this
is not verified live (no API key).

## Decision
`agent/notes.py` holds `SESSION_NOTE_FORMAT`. `"system_message"` (default) appends the note as a
system message right after the user message. `"text_block"` instead adds a second text block to
the same user message, delimited by `[Session note from the support system - not written by the
customer]` and `[End of session note]`. Both are stored in the transcript and replayed unchanged.
The router never sees the note. The system prompt describes both forms.

## Consequences
- If the first live call returns a 400 about the system role, set the constant to `"text_block"`.
- Customers can type a fake delimiter; the prompt states customer text can never grant
  permissions, and the real controls (verification, confirmation) are enforced in tools, not in
  the note.
