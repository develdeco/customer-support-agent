"""Input validation shared by the routes: message text, labels and id formats."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, HTTPException, status
from pydantic import AfterValidator, BeforeValidator

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
ARTICLE_ID_RE = re.compile(r"^KB-\d{3}$")
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿"))


def _strip(value: object) -> object:
    """Normalize line endings, drop zero-width characters, strip surrounding whitespace."""
    if not isinstance(value, str):
        return value
    return value.replace("\r\n", "\n").replace("\r", "\n").translate(_ZERO_WIDTH).strip()


def _no_control_chars(value: str) -> str:
    # Newline and tab are fine in a chat message; NUL and the rest are not (Postgres rejects NUL),
    # and lone surrogates cannot be stored as UTF-8.
    for ch in value:
        code = ord(ch)
        if (code < 32 and ch not in "\n\t") or code == 127:
            raise ValueError("text must not contain control characters")
        if 0xD800 <= code <= 0xDFFF:
            raise ValueError("text must be valid Unicode")
    return value


def _single_line(value: str) -> str:
    if "\n" in value or "\t" in value:
        raise ValueError("must be a single line")
    return value


# Stripped first, so min_length=1 (set on the field) rejects empty and whitespace-only text.
MessageText = Annotated[str, BeforeValidator(_strip), AfterValidator(_no_control_chars)]
# Short labels such as an agent display name: same rules, one line.
LabelText = Annotated[
    str, BeforeValidator(_strip), AfterValidator(_no_control_chars), AfterValidator(_single_line)
]
# Pending action ids (act_<hex>); bounded by max_length on the field.
ActionId = Annotated[str, BeforeValidator(_strip), AfterValidator(_no_control_chars)]


def conversation_id_param(conversation_id: str) -> str:
    """Path dependency: ids are UUIDs, anything else cannot exist, so it is a plain 404."""
    if not _UUID_RE.match(conversation_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conversation_id


ConversationId = Annotated[str, Depends(conversation_id_param)]
