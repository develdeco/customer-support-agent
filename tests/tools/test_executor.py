"""Executor guardrail tests against a real Postgres (isolated database, reseeded per test).

The "model" here is the test itself: it calls tools in arbitrary order with arbitrary arguments
and only the guard (as the runner would) can confirm actions.
"""

from __future__ import annotations

from decimal import Decimal
from itertools import count
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.commerce.service import PostgresCommerceService
from support_agent.contracts.commerce import TransientCommerceError
from support_agent.contracts.retrieval import SearchResponse
from support_agent.contracts.tools import (
    ACCOUNT_TOOLS,
    FaultMode,
    FaultSpec,
    PendingActionStatus,
    SessionState,
    ToolContext,
    ToolName,
    ToolResult,
    ToolStatus,
)
from support_agent.db.models import OrderRow, RefundRow
from support_agent.guardrails.turn_guard import BasicTurnGuard
from support_agent.tools.executor import DefaultToolExecutor

pytestmark = pytest.mark.integration

guard = BasicTurnGuard()
ids = count(1)


class StubRetriever:
    async def search(self, query: str, k: int = 5) -> SearchResponse:
        return SearchResponse(query=query, chunks=[], relevant=False)


class StubEscalator:
    async def escalate(self, *, conversation_id: str, reason: str, summary: str, priority: str):
        return "esc_1"


class Session:
    """One conversation: owns the state, the message counter and the executor."""

    def __init__(
        self,
        commerce: Any,
        *,
        limit: str = "150.00",
        faults: list[FaultSpec] | None = None,
    ) -> None:
        self.commerce = commerce
        self.state = SessionState()
        self.message_id = 0
        self.executor = DefaultToolExecutor(timeout_seconds=5, retry_backoff_seconds=0)
        self.limit = Decimal(limit)
        self.faults = faults or []

    def customer_says(self, text: str) -> list[str]:
        self.message_id += 1
        update = guard.on_user_message(
            self.state,
            text=text,
            message_id=self.message_id,
            confirm_action_id=None,
            decline_action_id=None,
        )
        return update.confirmed

    def ctx(self) -> ToolContext:
        return ToolContext(
            conversation_id="conv_1",
            state=self.state,
            latest_customer_message_id=self.message_id,
            commerce=self.commerce,
            retriever=StubRetriever(),
            escalator=StubEscalator(),
            refund_auto_approve_limit=self.limit,
            faults=self.faults,
        )

    async def call(self, name: str, **arguments: Any) -> ToolResult:
        record = await self.executor.execute(name, f"tu_{next(ids)}", arguments, self.ctx())
        self.last_attempts = record.attempts
        return record.result

    async def verify(self, email: str, order: str) -> ToolResult:
        return await self.call("verify_customer", email=email, order_number=order)

    async def verified_as(self, email: str, order: str) -> Session:
        result = await self.verify(email, order)
        assert result.ok, result
        return self


MAYA = ("maya.okafor@example.com", "QM-100001")


@pytest.fixture
def session(commerce: PostgresCommerceService) -> Session:
    return Session(commerce)


async def refunds_of(engine: AsyncEngine, order: str) -> list[Decimal]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            select(RefundRow.amount).where(RefundRow.order_number == order).order_by(RefundRow.id)
        )
        return [r[0] for r in rows]


async def order_status(engine: AsyncEngine, order: str) -> str:
    async with engine.connect() as conn:
        return (
            await conn.execute(select(OrderRow.status).where(OrderRow.order_number == order))
        ).scalar_one()


async def total_refund_rows(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(select(func.count()).select_from(RefundRow))).scalar_one()


# --- verification -------------------------------------------------------------------------


async def test_verify_success_sets_state(session: Session) -> None:
    result = await session.verify(*MAYA)
    assert result.ok
    assert session.state.verified and session.state.verified_via == "email_order"
    assert session.state.customer_id == 1


async def test_verify_is_case_insensitive_and_idempotent(session: Session) -> None:
    assert (await session.verify("MAYA.OKAFOR@EXAMPLE.COM", "qm-100001")).ok is False  # pattern
    assert (await session.verify("MAYA.OKAFOR@EXAMPLE.COM", "QM-100001")).ok
    again = await session.verify("someone.else@example.com", "QM-100002")
    assert again.ok and session.state.customer_id == 1  # no identity switch


async def test_failure_message_does_not_reveal_which_part_was_wrong(session: Session) -> None:
    wrong_email = await session.verify("nobody@example.com", "QM-100001")
    wrong_order = await session.verify("maya.okafor@example.com", "QM-100002")
    unknown_order = await session.verify("maya.okafor@example.com", "QM-999999")
    assert wrong_email.status is ToolStatus.DENIED and wrong_email.guardrail == "P-VERIFY"
    # same text apart from the attempts-left counter
    first_sentences = {r.message.split(" Do not say")[0] for r in (wrong_email, wrong_order)}
    assert len(first_sentences) == 1
    assert unknown_order.message.split(" Do not say")[0] in first_sentences
    assert not session.state.verified


async def test_three_failures_lock_verification_even_with_correct_credentials(
    session: Session,
) -> None:
    for _ in range(3):
        assert (await session.verify("x@example.com", "QM-100001")).status is ToolStatus.DENIED
    assert session.state.failed_verification_attempts == 3
    locked = await session.verify(*MAYA)
    assert locked.status is ToolStatus.DENIED and "human" in locked.message
    assert not session.state.verified


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_order", {"order_number": "QM-100001"}),
        ("list_customer_orders", {}),
        ("check_refund_eligibility", {"order_number": "QM-100001"}),
        ("issue_refund", {"order_number": "QM-100001", "amount": 10, "reason": "damaged"}),
        ("cancel_order", {"order_number": "QM-100008", "reason": "changed mind"}),
        (
            "update_shipping_address",
            {
                "order_number": "QM-100008",
                "line1": "1 Main St",
                "city": "Austin",
                "state": "TX",
                "postal_code": "78701",
            },
        ),
    ],
)
async def test_account_tools_are_denied_until_verified(
    session: Session, seeded: AsyncEngine, tool: str, args: dict[str, Any]
) -> None:
    assert ToolName(tool) in ACCOUNT_TOOLS
    before = await total_refund_rows(seeded)
    result = await session.call(tool, **args)
    assert result.status is ToolStatus.DENIED and result.guardrail == "P-VERIFY"
    assert session.state.pending_actions == []
    assert await total_refund_rows(seeded) == before


# --- ownership ------------------------------------------------------------------------------


async def test_other_customers_orders_look_exactly_like_missing_orders(session: Session) -> None:
    await session.verified_as(*MAYA)
    zoe_order = "QM-100018"
    for tool, extra in [
        ("get_order", {}),
        ("check_refund_eligibility", {}),
        ("issue_refund", {"amount": 5, "reason": "just because"}),
        ("cancel_order", {"reason": "just because"}),
        (
            "update_shipping_address",
            {"line1": "9 Evil Rd", "city": "Austin", "state": "TX", "postal_code": "78701"},
        ),
    ]:
        other = await session.call(tool, order_number=zoe_order, **extra)
        missing = await session.call(tool, order_number="QM-999999", **extra)
        assert other.status is ToolStatus.NOT_FOUND
        assert (other.status, other.message, other.data, other.guardrail) == (
            missing.status,
            missing.message,
            missing.data,
            missing.guardrail,
        )
        assert "QM-100018" not in other.message
    assert session.state.pending_actions == [] and session.state.eligibility_checks == {}


async def test_list_orders_returns_only_own_orders(session: Session) -> None:
    await session.verified_as("lucas.moreau@example.org", "QM-100012")
    result = await session.call("list_customer_orders")
    numbers = {o["order_number"] for o in result.data["orders"]}
    assert {"QM-100012", "QM-100013", "QM-100014"} <= numbers
    assert "QM-100001" not in numbers and "QM-100018" not in numbers


async def test_get_order_returns_what_an_agent_needs(session: Session) -> None:
    await session.verified_as("ethan.park@example.com", "QM-100010")
    data = (await session.call("get_order", order_number="QM-100010")).data
    for key in (
        "status",
        "items",
        "total",
        "shipping_fee",
        "refunded_total",
        "shipping_method",
        "carrier",
        "tracking_number",
        "placed_at",
        "shipped_at",
        "delivered_at",
        "shipping_address",
    ):
        assert key in data
    assert data["status"] == "shipped" and data["tracking_number"]
    assert "customer_id" not in data and "email" not in str(data)


async def test_check_refund_eligibility_stores_a_snapshot(session: Session) -> None:
    await session.verified_as(*MAYA)
    result = await session.call("check_refund_eligibility", order_number="QM-100001")
    assert result.ok and result.data["max_refundable"] == "82.05" and result.data["eligible"]
    snapshot = session.state.eligibility_checks["QM-100001"]
    assert snapshot.eligibility.eligible and snapshot.eligibility.max_refundable == Decimal("82.05")


# --- refunds: guardrails before confirmation -----------------------------------------------


async def test_refund_requires_a_prior_eligibility_check(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as(*MAYA)
    result = await session.call("issue_refund", order_number="QM-100001", amount=10, reason="size")
    assert result.status is ToolStatus.DENIED and "check_refund_eligibility" in result.message
    assert session.state.pending_actions == []


@pytest.mark.parametrize(
    ("email", "order", "guardrail"),
    [
        ("daniel.reyes@example.net", "QM-100002", "P-RETURN-WINDOW"),
        ("priya.natarajan@example.org", "QM-100003", "P-FINAL-SALE"),
        ("sofia.rossi@example.com", "QM-100007", "P-REFUND-AMOUNT"),
        ("liam.walsh@example.net", "QM-100008", "P-REFUND-AMOUNT"),
        ("hannah.schmidt@example.net", "QM-100011", "P-REFUND-AMOUNT"),
    ],
)
async def test_ineligible_orders_cannot_be_refunded(
    session: Session, seeded: AsyncEngine, email: str, order: str, guardrail: str
) -> None:
    await session.verified_as(email, order)
    check = await session.call("check_refund_eligibility", order_number=order)
    assert check.ok and check.data["eligible"] is False
    result = await session.call("issue_refund", order_number=order, amount=1, reason="please")
    assert result.status is ToolStatus.DENIED and result.guardrail == guardrail
    assert session.state.pending_actions == []


async def test_amount_above_max_is_denied_with_the_max(session: Session) -> None:
    await session.verified_as("tom.becker@example.com", "QM-100004")
    await session.call("check_refund_eligibility", order_number="QM-100004")
    result = await session.call("issue_refund", order_number="QM-100004", amount=60, reason="all")
    assert result.status is ToolStatus.DENIED and "49.00" in result.message
    assert result.guardrail == "P-REFUND-AMOUNT" and session.state.pending_actions == []
    ok = await session.call("issue_refund", order_number="QM-100004", amount=49, reason="skillet")
    assert ok.status is ToolStatus.NEEDS_CONFIRMATION


async def test_prior_refunds_reduce_the_max(session: Session) -> None:
    await session.verified_as("omar.haddad@example.org", "QM-100006")
    await session.call("check_refund_eligibility", order_number="QM-100006")
    over = await session.call("issue_refund", order_number="QM-100006", amount=90.01, reason="xyz")
    assert over.status is ToolStatus.DENIED and "90.00" in over.message


async def test_refund_above_auto_approval_limit_requires_a_human(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as("grace.liu@example.net", "QM-100005")
    await session.call("check_refund_eligibility", order_number="QM-100005")
    result = await session.call("issue_refund", order_number="QM-100005", amount=200, reason="big")
    assert result.status is ToolStatus.REQUIRES_HUMAN and result.guardrail == "P-REFUND-LIMIT"
    assert "escalate" in result.message.lower() and session.state.pending_actions == []
    # exactly at the limit is allowed (needs confirmation), a cent above is not
    at = await session.call("issue_refund", order_number="QM-100005", amount=150, reason="okay")
    assert at.status is ToolStatus.NEEDS_CONFIRMATION
    above = await session.call(
        "issue_refund", order_number="QM-100005", amount=150.01, reason="xyz"
    )
    assert above.status is ToolStatus.REQUIRES_HUMAN


async def test_limit_is_cumulative_per_order_so_refunds_cannot_be_split(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as("grace.liu@example.net", "QM-100005")
    await session.call("check_refund_eligibility", order_number="QM-100005")
    first = {"order_number": "QM-100005", "amount": 140, "reason": "part one"}
    assert (await session.call("issue_refund", **first)).status is ToolStatus.NEEDS_CONFIRMATION
    session.customer_says("yes")
    assert (await session.call("issue_refund", **first)).ok
    session.customer_says("now refund another 140 please")
    await session.call("check_refund_eligibility", order_number="QM-100005")
    second = {"order_number": "QM-100005", "amount": 140, "reason": "part two"}
    result = await session.call("issue_refund", **second)
    assert result.status is ToolStatus.REQUIRES_HUMAN and result.guardrail == "P-REFUND-LIMIT"
    assert result.data["already_refunded_by_assistant"] == "140.00"
    assert await refunds_of(seeded, "QM-100005") == [Decimal("140.00")]


async def test_limit_is_enforced_again_at_execution(session: Session, seeded: AsyncEngine) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    args = {"order_number": "QM-100001", "amount": 50, "reason": "size"}
    assert (await session.call("issue_refund", **args)).status is ToolStatus.NEEDS_CONFIRMATION
    session.customer_says("yes")
    session.limit = Decimal("10.00")  # limit lowered after confirmation
    result = await session.call("issue_refund", **args)
    assert result.status is ToolStatus.REQUIRES_HUMAN
    assert await refunds_of(seeded, "QM-100001") == []


# --- the two-phase flow ---------------------------------------------------------------------


async def test_full_refund_flow_executes_exactly_once(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as(*MAYA)
    session.customer_says("I want to return my order, refund 20 please")
    await session.call("check_refund_eligibility", order_number="QM-100001")
    args = {"order_number": "QM-100001", "amount": 20, "reason": "wrong size"}

    proposed = await session.call("issue_refund", **args)
    assert proposed.status is ToolStatus.NEEDS_CONFIRMATION
    action_id = proposed.data["action_id"]
    assert "20.00" in proposed.data["summary"] and "QM-100001" in proposed.data["summary"]

    # The model hammering the tool, even with different text, cannot execute it.
    for _ in range(3):
        again = await session.call("issue_refund", **{**args, "reason": "other words"})
        assert again.status is ToolStatus.NEEDS_CONFIRMATION
        assert again.data["action_id"] == action_id
    assert len(session.state.pending_actions) == 1
    assert await refunds_of(seeded, "QM-100001") == []

    assert session.customer_says("yes please") == [action_id]
    done = await session.call("issue_refund", **args)
    assert done.ok and done.data["amount"] == "20.00"
    action = session.state.pending_actions[0]
    assert action.status is PendingActionStatus.EXECUTED and action.executed_at

    repeat = await session.call("issue_refund", **args)
    assert repeat.ok and repeat.data["refund_id"] == done.data["refund_id"]
    assert await refunds_of(seeded, "QM-100001") == [Decimal("20.00")]

    # A later customer message: the same arguments are a fresh proposal, never a silent no-op
    # and never an execution without a new confirmation.
    session.customer_says("thanks! can you do another 20?")
    second = await session.call("issue_refund", **args)
    assert second.status is ToolStatus.NEEDS_CONFIRMATION
    assert second.data["action_id"] != action_id
    assert await refunds_of(seeded, "QM-100001") == [Decimal("20.00")]


async def test_confirmation_of_a_different_amount_does_not_execute(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    first = {"order_number": "QM-100001", "amount": 20, "reason": "xyz"}
    await session.call("issue_refund", **first)
    session.customer_says("yes")
    bigger = await session.call("issue_refund", **{**first, "amount": 80})
    assert bigger.status is ToolStatus.NEEDS_CONFIRMATION  # new proposal, not the confirmed one
    assert await refunds_of(seeded, "QM-100001") == []
    statuses = {a.arguments["amount"]: a.status for a in session.state.pending_actions}
    assert statuses["20.00"] is PendingActionStatus.SUPERSEDED
    assert statuses["80.00"] is PendingActionStatus.PROPOSED


async def test_the_message_that_triggered_the_proposal_cannot_confirm_it(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    session.customer_says("yes, refund 20 on QM-100001, go ahead")  # message 1
    args = {"order_number": "QM-100001", "amount": 20, "reason": "xyz"}
    assert (await session.call("issue_refund", **args)).status is ToolStatus.NEEDS_CONFIRMATION
    assert (await session.call("issue_refund", **args)).status is ToolStatus.NEEDS_CONFIRMATION
    assert await refunds_of(seeded, "QM-100001") == []


async def test_declined_action_is_not_executed(session: Session, seeded: AsyncEngine) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    args = {"order_number": "QM-100001", "amount": 20, "reason": "xyz"}
    first = await session.call("issue_refund", **args)
    assert session.customer_says("no, never mind") == []
    assert session.state.pending_actions[0].status is PendingActionStatus.DECLINED
    retry = await session.call("issue_refund", **args)
    assert retry.status is ToolStatus.NEEDS_CONFIRMATION
    assert retry.data["action_id"] != first.data["action_id"]
    assert await refunds_of(seeded, "QM-100001") == []


async def test_new_proposal_supersedes_the_old_one(session: Session, seeded: AsyncEngine) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    twenty = await session.call("issue_refund", order_number="QM-100001", amount=20, reason="aaa")
    thirty = await session.call("issue_refund", order_number="QM-100001", amount=30, reason="bbb")
    old, new = session.state.pending_actions
    assert old.status is PendingActionStatus.SUPERSEDED
    assert new.status is PendingActionStatus.PROPOSED
    assert session.customer_says("yes") == [thirty.data["action_id"]]
    assert twenty.data["action_id"] != thirty.data["action_id"]
    done = await session.call("issue_refund", order_number="QM-100001", amount=30, reason="bbb")
    assert done.ok
    assert await refunds_of(seeded, "QM-100001") == [Decimal("30.00")]
    # the superseded 20.00 can no longer be executed
    stale = await session.call("issue_refund", order_number="QM-100001", amount=20, reason="aaa")
    assert stale.status is ToolStatus.NEEDS_CONFIRMATION
    assert await refunds_of(seeded, "QM-100001") == [Decimal("30.00")]


async def test_refund_amount_is_normalized_to_cents(session: Session) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    a = await session.call("issue_refund", order_number="QM-100001", amount=20, reason="aaa")
    b = await session.call("issue_refund", order_number="QM-100001", amount=20.0, reason="bbb")
    c = await session.call("issue_refund", order_number="QM-100001", amount=20.001, reason="ccc")
    assert a.data["action_id"] == b.data["action_id"] == c.data["action_id"]


async def test_state_changes_between_proposal_and_execution_are_rechecked(
    session: Session, seeded: AsyncEngine, commerce: PostgresCommerceService
) -> None:
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    args = {"order_number": "QM-100001", "amount": 70, "reason": "xyz"}
    await session.call("issue_refund", **args)
    session.customer_says("yes")
    # a human refunds 30.00 in the meantime: only 52.05 is left, 70 must now be denied
    await commerce.issue_refund(
        "QM-100001", Decimal("30"), "human", created_by="human", idempotency_key="h1"
    )
    result = await session.call("issue_refund", **args)
    assert result.status is ToolStatus.DENIED and "52.05" in result.message
    assert await refunds_of(seeded, "QM-100001") == [Decimal("30.00")]


# --- cancel and address change --------------------------------------------------------------


async def test_cancel_flow(session: Session, seeded: AsyncEngine) -> None:
    await session.verified_as("liam.walsh@example.net", "QM-100008")
    session.customer_says("please cancel QM-100008")
    args = {"order_number": "QM-100008", "reason": "changed my mind"}
    proposed = await session.call("cancel_order", **args)
    assert proposed.status is ToolStatus.NEEDS_CONFIRMATION
    assert "QM-100008" in proposed.data["summary"]
    assert await order_status(seeded, "QM-100008") == "pending"
    session.customer_says("yes")
    done = await session.call("cancel_order", **args)
    assert done.ok and done.data["status"] == "cancelled"
    again = await session.call("cancel_order", **args)
    assert again.ok
    assert await order_status(seeded, "QM-100008") == "cancelled"
    assert len(await refunds_of(seeded, "QM-100008")) == 1


@pytest.mark.parametrize(
    ("email", "order"),
    [
        ("ethan.park@example.com", "QM-100010"),
        ("maya.okafor@example.com", "QM-100001"),
        ("hannah.schmidt@example.net", "QM-100011"),
    ],
)
async def test_cancel_denied_for_shipped_delivered_cancelled(
    session: Session, seeded: AsyncEngine, email: str, order: str
) -> None:
    await session.verified_as(email, order)
    before = await order_status(seeded, order)
    result = await session.call("cancel_order", order_number=order, reason="no longer needed")
    assert result.status is ToolStatus.DENIED and result.guardrail == "P-CANCEL"
    assert session.state.pending_actions == []
    assert await order_status(seeded, order) == before


ADDRESS = {
    "line1": "12 Harbor Lane",
    "line2": "Apt 4",
    "city": "Portland",
    "state": "OR",
    "postal_code": "97201",
}


async def test_address_change_flow(session: Session, seeded: AsyncEngine) -> None:
    await session.verified_as("aisha.bello@example.org", "QM-100009")
    args = {"order_number": "QM-100009", **ADDRESS}
    proposed = await session.call("update_shipping_address", **args)
    assert proposed.status is ToolStatus.NEEDS_CONFIRMATION
    assert "Portland" in proposed.data["summary"]
    # whitespace and case differences are the same address
    session.customer_says("that's correct, proceed")
    same = await session.call(
        "update_shipping_address", **{**args, "city": "  portland ", "line1": "12  harbor lane"}
    )
    assert same.ok and same.data["shipping_address"]["city"] == "portland"
    again = await session.call("update_shipping_address", **args)
    assert again.ok
    async with seeded.connect() as conn:
        stored = (
            await conn.execute(
                select(OrderRow.shipping_address).where(OrderRow.order_number == "QM-100009")
            )
        ).scalar_one()
    assert stored["postal_code"] == "97201"


async def test_address_change_denied_after_shipping_and_for_bad_input(session: Session) -> None:
    await session.verified_as("ethan.park@example.com", "QM-100010")
    locked = await session.call("update_shipping_address", order_number="QM-100010", **ADDRESS)
    assert locked.status is ToolStatus.DENIED and locked.guardrail == "P-ADDRESS"
    session2 = Session(session.commerce)
    await session2.verified_as("aisha.bello@example.org", "QM-100009")
    bad_state = await session2.call(
        "update_shipping_address", order_number="QM-100009", **{**ADDRESS, "state": "ZZ"}
    )
    assert bad_state.status is ToolStatus.INVALID_INPUT
    bad_zip = await session2.call(
        "update_shipping_address", order_number="QM-100009", **{**ADDRESS, "postal_code": "9720"}
    )
    assert bad_zip.status is ToolStatus.INVALID_INPUT
    assert session2.state.pending_actions == []


async def test_same_tool_different_orders_confirm_independently(
    session: Session, seeded: AsyncEngine
) -> None:
    await session.verified_as("lucas.moreau@example.org", "QM-100012")
    a = await session.call("cancel_order", order_number="QM-100014", reason="mistake")
    assert a.status is ToolStatus.NEEDS_CONFIRMATION
    b = await session.call("update_shipping_address", order_number="QM-100014", **ADDRESS)
    assert b.status is ToolStatus.NEEDS_CONFIRMATION
    assert session.customer_says("yes, QM-100014") == []  # two proposals on one order: ambiguous
    assert await order_status(seeded, "QM-100014") == "pending"


# --- fault injection ------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [FaultMode.TRANSIENT_ERROR, FaultMode.TIMEOUT])
async def test_one_fault_is_retried_and_succeeds_once(
    commerce: PostgresCommerceService, seeded: AsyncEngine, mode: FaultMode
) -> None:
    session = Session(commerce)
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    args = {"order_number": "QM-100001", "amount": 20, "reason": "xyz"}
    session.faults.append(FaultSpec(tool=ToolName.ISSUE_REFUND, mode=mode, times=1))
    # the fault eats the first attempt of the proposal call; the retry proposes normally
    assert (await session.call("issue_refund", **args)).status is ToolStatus.NEEDS_CONFIRMATION
    assert session.last_attempts == 2
    session.customer_says("yes")
    session.faults.append(FaultSpec(tool=ToolName.ISSUE_REFUND, mode=mode, times=1))
    done = await session.call("issue_refund", **args)
    assert done.ok and session.last_attempts == 2
    assert await refunds_of(seeded, "QM-100001") == [Decimal("20.00")]


@pytest.mark.parametrize("mode", [FaultMode.TRANSIENT_ERROR, FaultMode.TIMEOUT])
async def test_two_faults_return_an_error_and_change_nothing(
    commerce: PostgresCommerceService, seeded: AsyncEngine, mode: FaultMode
) -> None:
    session = Session(commerce)
    await session.verified_as(*MAYA)
    await session.call("check_refund_eligibility", order_number="QM-100001")
    args = {"order_number": "QM-100001", "amount": 20, "reason": "xyz"}
    await session.call("issue_refund", **args)
    session.customer_says("yes")
    session.faults.append(FaultSpec(tool=ToolName.ISSUE_REFUND, mode=mode, times=2))
    result = await session.call("issue_refund", **args)
    assert result.status is ToolStatus.ERROR and "Nothing was changed" in result.message
    assert session.last_attempts == 2
    assert await refunds_of(seeded, "QM-100001") == []
    assert session.state.pending_actions[0].status is PendingActionStatus.CONFIRMED
    # the confirmed action is still usable afterwards, once
    assert (await session.call("issue_refund", **args)).ok
    assert await refunds_of(seeded, "QM-100001") == [Decimal("20.00")]


class FlakyCommerce:
    """Delegates to the real service but fails after the write committed, once."""

    def __init__(self, inner: PostgresCommerceService, method: str) -> None:
        self._inner = inner
        self._method = method
        self.failures_left = 1

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._inner, name)
        if name != self._method:
            return target

        async def wrapper(*a: Any, **kw: Any) -> Any:
            result = await target(*a, **kw)
            if self.failures_left > 0:
                self.failures_left -= 1
                raise TransientCommerceError("connection dropped after commit")
            return result

        return wrapper


@pytest.mark.parametrize(
    ("method", "tool", "email", "order", "args"),
    [
        (
            "issue_refund",
            "issue_refund",
            "maya.okafor@example.com",
            "QM-100001",
            {"amount": 20, "reason": "xyz"},
        ),
        (
            "cancel_order",
            "cancel_order",
            "liam.walsh@example.net",
            "QM-100008",
            {"reason": "xyz"},
        ),
        (
            "update_shipping_address",
            "update_shipping_address",
            "aisha.bello@example.org",
            "QM-100009",
            ADDRESS,
        ),
    ],
)
async def test_retry_after_a_commit_then_failure_does_not_write_twice(
    commerce: PostgresCommerceService,
    seeded: AsyncEngine,
    method: str,
    tool: str,
    email: str,
    order: str,
    args: dict[str, Any],
) -> None:
    flaky = FlakyCommerce(commerce, method)
    flaky.failures_left = 0
    session = Session(flaky)
    await session.verified_as(email, order)
    await session.call("check_refund_eligibility", order_number=order)
    await session.call(tool, order_number=order, **args)
    session.customer_says("yes")
    flaky.failures_left = 1
    result = await session.call(tool, order_number=order, **args)
    assert result.ok and session.last_attempts == 2
    assert len(await refunds_of(seeded, order)) == (1 if tool != "update_shipping_address" else 0)


# --- adversarial model ------------------------------------------------------------------------


async def test_nothing_irreversible_happens_without_a_confirming_message(
    session: Session, seeded: AsyncEngine
) -> None:
    """A model spraying every tool with every argument, never followed by a confirmation."""
    await session.verified_as(*MAYA)
    session.customer_says("hello")
    before = await total_refund_rows(seeded)
    for order in ("QM-100001", "QM-100008", "QM-100018", "QM-100005"):
        await session.call("check_refund_eligibility", order_number=order)
        for amount in (1, 20, 82.05, 200, 5000):
            await session.call("issue_refund", order_number=order, amount=amount, reason="try")
        await session.call("cancel_order", order_number=order, reason="try")
        await session.call("update_shipping_address", order_number=order, **ADDRESS)
    assert await total_refund_rows(seeded) == before
    assert await order_status(seeded, "QM-100008") == "pending"
    assert all(a.status is not PendingActionStatus.EXECUTED for a in session.state.pending_actions)


async def test_unknown_tool_and_bad_arguments_are_rejected(session: Session) -> None:
    await session.verified_as(*MAYA)
    assert (await session.call("drop_tables")).status is ToolStatus.INVALID_INPUT
    bad = await session.call("issue_refund", order_number="QM-100001", amount=-5, reason="xyz")
    assert bad.status is ToolStatus.INVALID_INPUT
    extra = await session.call("get_order", order_number="QM-100001", customer_id=2)
    assert extra.status is ToolStatus.INVALID_INPUT
    injected = await session.call("get_order", order_number="QM-100001' OR '1'='1")
    assert injected.status is ToolStatus.INVALID_INPUT


async def test_escalation_works_without_verification(session: Session) -> None:
    result = await session.call(
        "escalate_to_human",
        reason="customer_requested_human",
        summary="Customer wants a person to look at their account.",
    )
    assert result.ok and result.data["escalation_id"] == "esc_1"
