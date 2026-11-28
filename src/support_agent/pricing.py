"""Model pricing from config/pricing.yaml, used for per-turn cost."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import yaml

from support_agent.contracts.agent import Pricing, cost_of
from support_agent.contracts.model import Usage


def load_pricing(path: Path) -> dict[str, Pricing]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {
        model: Pricing(**{k: Decimal(str(v)) for k, v in prices.items()})
        for model, prices in (raw.get("models") or {}).items()
    }


def turn_cost(usage_by_model: dict[str, Usage], pricing: dict[str, Pricing]) -> Decimal | None:
    """Total USD for a turn, or None if any model used has no configured price."""
    total = Decimal("0")
    for model, usage in usage_by_model.items():
        price = pricing.get(model)
        if price is None:
            return None
        total += cost_of(usage, price)
    return total.quantize(Decimal("0.000001"))
