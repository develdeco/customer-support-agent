"""Builds the tool executor from Settings. Owned by the tools module."""

from __future__ import annotations

from support_agent.config import Settings
from support_agent.contracts.tools import ToolExecutor
from support_agent.tools.executor import DefaultToolExecutor


def build_tool_executor(settings: Settings) -> ToolExecutor:
    return DefaultToolExecutor(
        timeout_seconds=settings.tool_timeout_seconds,
        retry_backoff_seconds=settings.tool_retry_backoff_seconds,
    )
