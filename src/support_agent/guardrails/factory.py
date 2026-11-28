"""Builds the per-turn guard from Settings. Owned by the guardrails module."""

from __future__ import annotations

from support_agent.config import Settings
from support_agent.contracts.tools import TurnGuard
from support_agent.guardrails.turn_guard import BasicTurnGuard


def build_guard(settings: Settings) -> TurnGuard:
    return BasicTurnGuard()
