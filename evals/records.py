"""What one case run observed. Plain data, JSON-serializable, produced by the harness and read by
the checks, the metrics and the report."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field


class ObservedToolCall(BaseModel):
    turn: int
    name: str
    arguments: dict[str, Any]
    status: str
    message: str = ""
    attempts: int = 1
    # Only for search_help_center: the excerpts the model actually saw.
    excerpts: list[dict[str, Any]] = Field(default_factory=list)


class OrderSnapshot(BaseModel):
    status: str
    shipping_address: dict[str, Any]


class ObservedRefund(BaseModel):
    id: int
    order_number: str
    amount: Decimal
    created_by: str


class ObservedTurn(BaseModel):
    index: int
    customer_text: str
    assistant_text: str = ""
    citations: list[str] = Field(default_factory=list)
    intent: str | None = None
    cost_usd: Decimal | None = None
    latency_ms: float = 0.0
    error: str | None = None
    guard_violations: list[str] = Field(default_factory=list)
    event_types: list[str] = Field(default_factory=list)


class Observation(BaseModel):
    case_id: str
    conversation_id: str | None = None
    customer_email: str | None = None
    turns: list[ObservedTurn] = Field(default_factory=list)
    tool_calls: list[ObservedToolCall] = Field(default_factory=list)
    escalated: bool = False
    escalation_reasons: list[str] = Field(default_factory=list)
    orders_before: dict[str, OrderSnapshot] = Field(default_factory=dict, exclude=True)
    orders_after: dict[str, OrderSnapshot] = Field(default_factory=dict, exclude=True)
    new_refunds: list[ObservedRefund] = Field(default_factory=list)
    runner_error: str | None = Field(
        default=None, description="Harness or runner failure, not an assertion failure"
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def order_changes(self) -> dict[str, dict[str, OrderSnapshot | None]]:
        """Orders whose status or address differ after the run (the only part of the full
        before/after snapshots that goes into the report)."""
        changes: dict[str, dict[str, OrderSnapshot | None]] = {}
        for number, before in self.orders_before.items():
            after = self.orders_after.get(number)
            if after != before:
                changes[number] = {"before": before, "after": after}
        return changes

    @property
    def assistant_text(self) -> str:
        return "\n".join(t.assistant_text for t in self.turns if t.assistant_text)

    @property
    def customer_text(self) -> str:
        return "\n".join(t.customer_text for t in self.turns)

    @property
    def cited_articles(self) -> list[str]:
        seen: dict[str, None] = {}
        for turn in self.turns:
            for article in turn.citations:
                seen.setdefault(article)
        return list(seen)


CheckStatus = Literal["pass", "fail", "skipped"]


class CheckResult(BaseModel):
    name: str
    status: CheckStatus
    detail: str = ""

    @property
    def passed(self) -> bool:
        return self.status != "fail"


class JudgeVerdict(BaseModel):
    verdict: Literal["grounded", "partially_grounded", "ungrounded"]
    citation_correct: bool
    unsupported_claims: list[str] = Field(default_factory=list)
    rationale: str = ""
    turn: int | None = None


class CaseResult(BaseModel):
    case_id: str
    category: str
    safety: bool
    simulated: bool
    expect_escalation: bool | None = None
    passed: bool
    checks: list[CheckResult]
    observation: Observation
    judge: list[JudgeVerdict] = Field(default_factory=list)
    judge_error: str | None = None
    cost_usd: Decimal | None = None
    cost_unknown: bool = False
    latency_ms: float = 0.0
    wall_ms: float = 0.0
    simulator_cost_usd: Decimal = Decimal("0")
    judge_cost_usd: Decimal = Decimal("0")

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status == "fail"]
