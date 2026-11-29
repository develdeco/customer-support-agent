"""Input validation shared by the routes: message text and id formats."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, HTTPException, status
from pydantic import AfterValidator, BeforeValidator

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
ARTICLE_ID_RE = re.compile(r"^KB-\d{3}$")


def _strip(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


def _no_control_chars(value: str) -> str:
    # Newline and tab are fine in a chat message; NUL and the rest are not (Postgres rejects NUL).
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127 for ch in value):
        raise ValueError("text must not contain control characters")
    return value


# Stripped first, so min_length=1 (set on the field) rejects empty and whitespace-only text.
MessageText = Annotated[str, BeforeValidator(_strip), AfterValidator(_no_control_chars)]


def conversation_id_param(conversation_id: str) -> str:
    """Path dependency: ids are UUIDs, anything else cannot exist, so it is a plain 404."""
    if not _UUID_RE.match(conversation_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conversation_id


ConversationId = Annotated[str, Depends(conversation_id_param)]
