"""Tiny SSE client helpers for tests."""

from __future__ import annotations

import json
from typing import Any

import httpx


async def post_sse(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> list[tuple[str, Any]]:
    """POST and collect (event, data) pairs until the stream ends."""
    events: list[tuple[str, Any]] = []
    async with client.stream("POST", url, json=payload, headers=headers or {}) as response:
        assert response.status_code == 200, await response.aread()
        assert response.headers["content-type"].startswith("text/event-stream")
        event = "message"
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                events.append((event, json.loads(line[5:].strip())))
            elif line == "":
                event = "message"
    return events
