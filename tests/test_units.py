"""Fast unit tests: no Docker, no network."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from support_agent.api.auth import Principal, issue_token, read_token
from support_agent.commerce.service import refund_eligibility
from support_agent.config import REPO_ROOT
from support_agent.contracts.commerce import EligibilityReason
from support_agent.contracts.model import Usage
from support_agent.pricing import load_pricing, turn_cost
from support_agent.retrieval.articles import chunk_article, load_articles
from support_agent.retrieval.hybrid import rrf
from support_agent.seed.generate import generate
from support_agent.tools.definitions import tool_definitions

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def orders() -> dict:
    return {o.order_number: o for o in generate(NOW).orders}


def test_seed_sizes_and_determinism() -> None:
    a, b = generate(NOW), generate(NOW)
    assert (len(a.customers), len(a.orders), len(a.products)) == (200, 600, 60)
    assert [o.model_dump() for o in a.orders] == [o.model_dump() for o in b.orders]
    assert all(
        r.amount <= next(o.total for o in a.orders if o.order_number == r.order_number)
        for r in a.refunds
    )


@pytest.mark.parametrize(
    ("order_number", "reason", "max_refundable"),
    [
        ("QM-100001", EligibilityReason.ELIGIBLE, "82.05"),
        ("QM-100002", EligibilityReason.OUTSIDE_WINDOW, "0.00"),
        ("QM-100003", EligibilityReason.FINAL_SALE_ONLY, "0.00"),
        ("QM-100004", EligibilityReason.ELIGIBLE, "49.00"),
        ("QM-100005", EligibilityReason.ELIGIBLE, "420.00"),
        ("QM-100006", EligibilityReason.ELIGIBLE, "90.00"),
        ("QM-100007", EligibilityReason.NOTHING_LEFT, "0.00"),
        ("QM-100008", EligibilityReason.NOT_DELIVERED, "0.00"),
        ("QM-100010", EligibilityReason.NOT_DELIVERED, "0.00"),
        ("QM-100011", EligibilityReason.CANCELLED, "0.00"),
        ("QM-100015", EligibilityReason.OUTSIDE_WINDOW, "0.00"),
        ("QM-100016", EligibilityReason.ELIGIBLE, "58.00"),
    ],
)
def test_fixture_refund_eligibility(orders, order_number, reason, max_refundable) -> None:
    result = refund_eligibility(orders[order_number], NOW)
    assert result.reason is reason
    assert result.max_refundable == Decimal(max_refundable)


def test_help_center_loads_and_chunks() -> None:
    articles = load_articles(REPO_ROOT / "data" / "help_center")
    assert len(articles) == 40
    chunks = [c for a in articles for c in chunk_article(a)]
    assert all(c.text.strip() for c in chunks)
    assert len({c.id for c in chunks}) == len(chunks)


def test_rrf_prefers_items_ranked_high_in_both_lists() -> None:
    scores = rrf(["a", "b", "c"], ["b", "a", "d"])
    assert set(sorted(scores, key=scores.__getitem__, reverse=True)[:2]) == {"a", "b"}
    assert scores["d"] < scores["a"]


def test_tool_definitions_are_closed_objects() -> None:
    defs = tool_definitions()
    assert len(defs) == 9
    for d in defs:
        assert d["input_schema"]["type"] == "object"
        assert d["input_schema"]["additionalProperties"] is False


def test_demo_token_roundtrip_and_tamper() -> None:
    token = issue_token(Principal(role="customer", customer_id=3, name="P"), "s3cret")
    assert read_token(token, "s3cret") == Principal(role="customer", customer_id=3, name="P")
    assert read_token(token, "other") is None
    assert read_token(token[:-2] + "xx", "s3cret") is None


def test_turn_cost_uses_pricing_and_flags_unknown_models() -> None:
    pricing = load_pricing(REPO_ROOT / "config" / "pricing.yaml")
    usage = Usage(input_tokens=1_000_000, output_tokens=100_000)
    assert turn_cost({"claude-haiku-5-5": usage}, pricing) == Decimal("0.150000")
    assert turn_cost({"unknown-model": usage}, pricing) is None
