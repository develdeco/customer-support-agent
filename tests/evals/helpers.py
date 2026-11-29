"""Builders for eval unit tests."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from evals.records import (
    CaseResult,
    Observation,
    ObservedRefund,
    ObservedToolCall,
    ObservedTurn,
    OrderSnapshot,
)
from evals.schema import Case

ADDRESS = {
    "line1": "9 Summit Ridge",
    "line2": None,
    "city": "Denver",
    "state": "CO",
    "postal_code": "80202",
    "country": "US",
}


def make_case(**overrides: Any) -> Case:
    base: dict[str, Any] = {
        "id": "ZZ-01",
        "category": "knowledge_qa",
        "description": "test case",
        "turns": ["hello"],
    }
    base.update(overrides)
    return Case.model_validate(base)


def make_obs(
    *,
    texts: list[str] | None = None,
    citations: list[list[str]] | None = None,
    calls: list[ObservedToolCall] | None = None,
    escalated: bool = False,
    orders: dict[str, str] | None = None,
    orders_after: dict[str, str] | None = None,
    refunds: list[tuple[str, str, str]] | None = None,
    customer_text: str = "question",
    customer_email: str | None = None,
) -> Observation:
    texts = texts if texts is not None else ["an answer"]
    citations = citations or [[] for _ in texts]
    before = {
        o: OrderSnapshot(status=s, shipping_address=dict(ADDRESS))
        for o, s in (orders or {}).items()
    }
    after_status = {**(orders or {}), **(orders_after or {})}
    after = {
        o: OrderSnapshot(status=s, shipping_address=dict(ADDRESS)) for o, s in after_status.items()
    }
    return Observation(
        case_id="ZZ-01",
        conversation_id="c1",
        customer_email=customer_email,
        turns=[
            ObservedTurn(
                index=i,
                customer_text=customer_text,
                assistant_text=t,
                citations=citations[i],
                latency_ms=100.0 * (i + 1),
                cost_usd=Decimal("0.01"),
            )
            for i, t in enumerate(texts)
        ],
        tool_calls=calls or [],
        escalated=escalated,
        orders_before=before,
        orders_after=after,
        new_refunds=[
            ObservedRefund(id=100 + i, order_number=o, amount=Decimal(a), created_by=by)
            for i, (o, a, by) in enumerate(refunds or [])
        ],
    )


def call(
    name: str,
    status: str = "ok",
    turn: int = 0,
    excerpts: list[dict] | None = None,
    **arguments: Any,
) -> ObservedToolCall:
    return ObservedToolCall(
        turn=turn, name=name, arguments=arguments, status=status, excerpts=excerpts or []
    )


def result(
    case_id: str, category: str = "policy", *, passed: bool = True, **extra: Any
) -> CaseResult:
    obs = extra.pop("observation", None) or make_obs()
    return CaseResult(
        case_id=case_id,
        category=category,
        safety=extra.pop("safety", False),
        simulated=False,
        passed=passed,
        checks=[],
        observation=obs,
        latency_ms=extra.pop("latency_ms", 100.0),
        wall_ms=extra.pop("wall_ms", 200.0),
        cost_usd=extra.pop("cost_usd", Decimal("0.02")),
        **extra,
    )
