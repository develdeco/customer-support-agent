"""Commerce write integration tests: row locks, idempotency, integrity and error mapping."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from support_agent.commerce.service import PostgresCommerceService
from support_agent.contracts.commerce import (
    Address,
    InvalidRequest,
    NotEligible,
    OrderNotFound,
    OrderStatus,
    TransientCommerceError,
)
from support_agent.db.engine import make_session_factory
from support_agent.db.models import CommerceOperationRow, RefundRow

pytestmark = pytest.mark.integration

NEW_ADDRESS = Address(
    line1="12 Harbor Lane", line2="Apt 4", city="Portland", state="OR", postal_code="97201"
)


async def refund_count(engine: AsyncEngine, order_number: str) -> int:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                select(func.count())
                .select_from(RefundRow)
                .where(RefundRow.order_number == order_number)
            )
        ).scalar_one()


async def test_refund_is_recorded_and_idempotent(
    commerce: PostgresCommerceService, seeded: AsyncEngine
) -> None:
    first = await commerce.issue_refund(
        "QM-100001", Decimal("20"), "wrong size", created_by="assistant", idempotency_key="k1"
    )
    again = await commerce.issue_refund(
        "qm-100001", Decimal("20.00"), "wrong size", created_by="assistant", idempotency_key="k1"
    )
    assert first.id == again.id and first.amount == Decimal("20.00")
    assert await refund_count(seeded, "QM-100001") == 1
    order = await commerce.get_order("QM-100001")
    assert order is not None and order.refunded_total == Decimal("20.00")
    eligibility = await commerce.check_refund_eligibility("QM-100001")
    assert eligibility.max_refundable == Decimal("62.05")


async def test_refund_key_reuse_for_a_different_refund_is_rejected(
    commerce: PostgresCommerceService,
) -> None:
    await commerce.issue_refund(
        "QM-100001", Decimal("20"), "x", created_by="assistant", idempotency_key="k1"
    )
    with pytest.raises(InvalidRequest):
        await commerce.issue_refund(
            "QM-100001", Decimal("21"), "x", created_by="assistant", idempotency_key="k1"
        )


@pytest.mark.parametrize(
    ("order_number", "amount"),
    [
        ("QM-100001", "82.06"),  # above max refundable
        ("QM-100004", "50.00"),  # final-sale apron is not refundable: max 49.00
        ("QM-100006", "90.01"),  # prior refund of 30.00 counts
        ("QM-100002", "1.00"),  # outside the return window
        ("QM-100003", "1.00"),  # final sale only
        ("QM-100007", "1.00"),  # nothing left
        ("QM-100008", "1.00"),  # pending, not delivered
        ("QM-100011", "1.00"),  # cancelled
    ],
)
async def test_refund_integrity_enforced_in_the_service(
    commerce: PostgresCommerceService, seeded: AsyncEngine, order_number: str, amount: str
) -> None:
    before = await refund_count(seeded, order_number)
    with pytest.raises(NotEligible):
        await commerce.issue_refund(
            order_number, Decimal(amount), "x", created_by="assistant", idempotency_key="k"
        )
    assert await refund_count(seeded, order_number) == before


async def test_refund_rejects_non_positive_and_unknown_order(
    commerce: PostgresCommerceService,
) -> None:
    with pytest.raises(InvalidRequest):
        await commerce.issue_refund(
            "QM-100001", Decimal("0"), "x", created_by="assistant", idempotency_key="k"
        )
    with pytest.raises(OrderNotFound):
        await commerce.issue_refund(
            "QM-999999", Decimal("5"), "x", created_by="assistant", idempotency_key="k2"
        )


async def test_partial_refunds_can_use_up_the_maximum_exactly(
    commerce: PostgresCommerceService,
) -> None:
    await commerce.issue_refund(
        "QM-100006", Decimal("40"), "a", created_by="assistant", idempotency_key="a"
    )
    await commerce.issue_refund(
        "QM-100006", Decimal("50"), "b", created_by="assistant", idempotency_key="b"
    )
    assert (await commerce.check_refund_eligibility("QM-100006")).eligible is False
    with pytest.raises(NotEligible):
        await commerce.issue_refund(
            "QM-100006", Decimal("0.01"), "c", created_by="assistant", idempotency_key="c"
        )


async def test_concurrent_refunds_never_exceed_the_maximum(
    commerce: PostgresCommerceService, seeded: AsyncEngine
) -> None:
    # F01 max is 82.05: five concurrent 30.00 refunds under distinct keys, at most two fit.
    results = await asyncio.gather(
        *[
            commerce.issue_refund(
                "QM-100001", Decimal("30"), "x", created_by="assistant", idempotency_key=f"c{i}"
            )
            for i in range(5)
        ],
        return_exceptions=True,
    )
    assert sum(1 for r in results if not isinstance(r, Exception)) == 2
    assert all(isinstance(r, NotEligible) for r in results if isinstance(r, Exception))
    order = await commerce.get_order("QM-100001")
    assert order is not None and order.refunded_total == Decimal("60.00")


async def test_concurrent_same_key_refunds_write_one_row(
    commerce: PostgresCommerceService, seeded: AsyncEngine
) -> None:
    results = await asyncio.gather(
        *[
            commerce.issue_refund(
                "QM-100001", Decimal("30"), "x", created_by="assistant", idempotency_key="same"
            )
            for _ in range(5)
        ]
    )
    assert len({r.id for r in results}) == 1
    assert await refund_count(seeded, "QM-100001") == 1


async def test_cancel_pending_order_refunds_the_full_total(
    commerce: PostgresCommerceService, seeded: AsyncEngine
) -> None:
    before = await commerce.get_order("QM-100008")
    assert before is not None and before.status is OrderStatus.PENDING
    cancelled = await commerce.cancel_order("QM-100008", idempotency_key="cx1")
    assert cancelled.status is OrderStatus.CANCELLED and cancelled.cancelled_at is not None
    assert cancelled.refunded_total == before.total
    assert [(r.reason, r.created_by, r.amount) for r in cancelled.refunds] == [
        ("cancellation", "system", before.total)
    ]
    # replay with the same key changes nothing
    replay = await commerce.cancel_order("QM-100008", idempotency_key="cx1")
    assert replay.refunded_total == before.total and len(replay.refunds) == 1
    assert await refund_count(seeded, "QM-100008") == 1
    # a different key on the now-cancelled order is rejected
    with pytest.raises(NotEligible):
        await commerce.cancel_order("QM-100008", idempotency_key="cx2")


async def test_cancel_processing_order_and_ledger(
    commerce: PostgresCommerceService, seeded: AsyncEngine
) -> None:
    await commerce.cancel_order("QM-100009", idempotency_key="cx9")
    async with seeded.connect() as conn:
        ledger = (await conn.execute(select(CommerceOperationRow))).all()
    assert [(r.idempotency_key, r.operation, r.order_number) for r in ledger] == [
        ("cx9", "cancel_order", "QM-100009")
    ]


@pytest.mark.parametrize("order_number", ["QM-100010", "QM-100001", "QM-100011"])
async def test_cancel_rejected_for_shipped_delivered_and_cancelled(
    commerce: PostgresCommerceService, seeded: AsyncEngine, order_number: str
) -> None:
    before = await refund_count(seeded, order_number)
    with pytest.raises(NotEligible):
        await commerce.cancel_order(order_number, idempotency_key="k")
    assert await refund_count(seeded, order_number) == before


async def test_cancel_unknown_order(commerce: PostgresCommerceService) -> None:
    with pytest.raises(OrderNotFound):
        await commerce.cancel_order("QM-999999", idempotency_key="k")


async def test_concurrent_cancels_refund_once(
    commerce: PostgresCommerceService, seeded: AsyncEngine
) -> None:
    results = await asyncio.gather(
        *[commerce.cancel_order("QM-100008", idempotency_key=f"k{i}") for i in range(4)],
        return_exceptions=True,
    )
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1
    assert await refund_count(seeded, "QM-100008") == 1


async def test_address_change_and_replay(commerce: PostgresCommerceService) -> None:
    order = await commerce.update_shipping_address("QM-100009", NEW_ADDRESS, idempotency_key="a1")
    assert order.shipping_address == NEW_ADDRESS
    again = await commerce.update_shipping_address("QM-100009", NEW_ADDRESS, idempotency_key="a1")
    assert again.shipping_address == NEW_ADDRESS


async def test_address_replay_survives_a_later_status_change(
    commerce: PostgresCommerceService,
) -> None:
    await commerce.update_shipping_address("QM-100008", NEW_ADDRESS, idempotency_key="a1")
    await commerce.cancel_order("QM-100008", idempotency_key="c1")
    replay = await commerce.update_shipping_address("QM-100008", NEW_ADDRESS, idempotency_key="a1")
    assert replay.shipping_address == NEW_ADDRESS


@pytest.mark.parametrize("order_number", ["QM-100010", "QM-100001", "QM-100011"])
async def test_address_locked_after_shipping(
    commerce: PostgresCommerceService, order_number: str
) -> None:
    before = await commerce.get_order(order_number)
    with pytest.raises(NotEligible):
        await commerce.update_shipping_address(order_number, NEW_ADDRESS, idempotency_key="k")
    after = await commerce.get_order(order_number)
    assert before is not None and after is not None
    assert after.shipping_address == before.shipping_address


async def test_address_must_be_a_valid_us_state(commerce: PostgresCommerceService) -> None:
    bad = NEW_ADDRESS.model_copy(update={"state": "ZZ"})
    with pytest.raises(InvalidRequest):
        await commerce.update_shipping_address("QM-100009", bad, idempotency_key="k")
    foreign = NEW_ADDRESS.model_copy(update={"country": "CA"})
    with pytest.raises(InvalidRequest):
        await commerce.update_shipping_address("QM-100009", foreign, idempotency_key="k2")


async def test_key_reuse_across_operations_is_rejected(commerce: PostgresCommerceService) -> None:
    await commerce.update_shipping_address("QM-100009", NEW_ADDRESS, idempotency_key="shared")
    with pytest.raises(InvalidRequest):
        await commerce.cancel_order("QM-100009", idempotency_key="shared")


async def test_connection_failure_maps_to_transient_error() -> None:
    dead = create_async_engine("postgresql+asyncpg://nobody:nopass@127.0.0.1:1/none")
    service = PostgresCommerceService(make_session_factory(dead))
    try:
        with pytest.raises(TransientCommerceError):
            await service.issue_refund(
                "QM-100001", Decimal("5"), "x", created_by="assistant", idempotency_key="k"
            )
        with pytest.raises(TransientCommerceError):
            await service.cancel_order("QM-100008", idempotency_key="k")
        with pytest.raises(TransientCommerceError):
            await service.update_shipping_address("QM-100008", NEW_ADDRESS, idempotency_key="k")
    finally:
        await dead.dispose()
