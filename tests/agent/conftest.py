"""Fixtures for the agent graph tests: fully in-memory, no Docker, no network."""

from __future__ import annotations

import pytest

from support_agent.agent import graph


@pytest.fixture(autouse=True)
def _no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph, "GRAPH_RETRY_DELAY_SECONDS", 0.0)
