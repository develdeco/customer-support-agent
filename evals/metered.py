"""Wraps a ChatModel to tally usage and cost of the eval harness's own calls (simulator, judge)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from support_agent.contracts.agent import Pricing, cost_of
from support_agent.contracts.model import ChatModel, ModelCall, ModelResponse, TextCallback, Usage


class MeteredModel:
    def __init__(self, inner: ChatModel, pricing: dict[str, Pricing]) -> None:
        self._inner = inner
        self._pricing = pricing
        self.usage: dict[str, Usage] = defaultdict(Usage)  # purpose -> usage
        self.cost: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        self.unpriced: set[str] = set()
        self.calls: dict[str, int] = defaultdict(int)

    async def complete(self, call: ModelCall, on_text: TextCallback | None = None) -> ModelResponse:
        response = await self._inner.complete(call, on_text)
        self.calls[call.purpose] += 1
        self.usage[call.purpose] = self.usage[call.purpose] + response.usage
        price = self._pricing.get(response.model) or self._pricing.get(call.model)
        if price is None:
            self.unpriced.add(response.model)
        else:
            self.cost[call.purpose] += cost_of(response.usage, price)
        return response

    def snapshot(self, purpose: str) -> tuple[Decimal, int]:
        return self.cost[purpose], self.calls[purpose]
