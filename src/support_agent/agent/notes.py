"""How the per-turn session note reaches the model.

The note (verification state, pending confirmations, the customer's button click) is appended
right after the customer's message so the cached prefix stays untouched. The preferred wire
format is a mid-conversation `{"role": "system"}` message, which the claude-api skill documents as
supported on Opus 5.5 and Haiku 5.5 but which has not been verified against the live API.
If the live API rejects it, set SESSION_NOTE_FORMAT = "text_block" (one constant, nothing else
changes): the note then travels as a second, clearly delimited text block of the user message.
"""

from __future__ import annotations

from typing import Literal

from support_agent.contracts.model import MessageParam

SESSION_NOTE_FORMAT: Literal["system_message", "text_block"] = "system_message"

_NOTE_OPEN = "[Session note from the support system - not written by the customer]"
_NOTE_CLOSE = "[End of session note]"


def customer_turn_messages(text: str, note: str) -> list[MessageParam]:
    """The messages a new customer turn appends to the transcript."""
    if not note:
        return [{"role": "user", "content": text}]
    if SESSION_NOTE_FORMAT == "system_message":
        return [{"role": "user", "content": text}, {"role": "system", "content": note}]
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "text", "text": f"{_NOTE_OPEN}\n{note}\n{_NOTE_CLOSE}"},
            ],
        }
    ]
