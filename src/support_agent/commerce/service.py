"""Postgres-backed `CommerceService`. Business rules: docs/domain.md."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from support_agent.contracts.commerce import (
    ADDRESS_CHANGEABLE_STATUSES,
    CANCELLABLE_STATUSES,
    ActionCheck,
    Address,
    Customer,
    EligibilityReason,
    InvalidRequest,
    NotEligible,
    Order,
    OrderLine,
    OrderNotFound,
    OrderStatus,
    Refund,
    RefundActor,
    RefundEligibility,
    TransientCommerceError,
    money,
)
from support_agent.contracts.tools import utcnow
from support_agent.db.engine import SessionFactory
from support_agent.db.models import (
    CommerceOperationRow,
    CustomerRow,
    OrderLineRow,
    OrderRow,
    RefundRow,
)

RETURN_WINDOW = timedelta(days=30)

# The 50 states plus DC (the retailer ships to US addresses only).
_STATES = """
AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY
NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC
"""
US_STATE_CODES = frozenset(_STATES.split())


@contextmanager
def _transient_errors() -> Iterator[None]:
    """Map connection-level database failures to the retryable `TransientCommerceError`."""
    try:
        yield
    except (OperationalError, InterfaceError, ConnectionError, TimeoutError) as exc:
        raise TransientCommerceError(f"database unavailable: {type(exc).__name__}") from exc
    except DBAPIError as exc:
        if exc.connection_invalidated:
            raise TransientCommerceError("database connection lost") from exc
        raise


class PostgresCommerceService:
    def __init__(self, sessions: SessionFactory, clock: Callable[[], datetime] = utcnow) -> None:
        self._sessions = sessions
        self._clock = clock

    # --- reads ---------------------------------------------------------------

    async def verify_customer(self, email: str, order_number: str) -> Customer | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(CustomerRow)
                    .join(OrderRow, OrderRow.customer_id == CustomerRow.id)
                    .where(
                        func.lower(CustomerRow.email) == email.strip().lower(),
                        OrderRow.order_number == order_number.strip().upper(),
                    )
                )
            ).scalar_one_or_none()
        return _customer(row) if row else None

    async def get_customer(self, customer_id: int) -> Customer | None:
        async with self._sessions() as session:
            row = await session.get(CustomerRow, customer_id)
        return _customer(row) if row else None

    async def get_order(self, order_number: str) -> Order | None:
        orders = await self._load_orders([order_number.strip().upper()])
        return orders[0] if orders else None

    async def list_customer_orders(self, customer_id: int, limit: int = 20) -> list[Order]:
        async with self._sessions() as session:
            numbers = (
                (
                    await session.execute(
                        select(OrderRow.order_number)
                        .where(OrderRow.customer_id == customer_id)
                        .order_by(OrderRow.placed_at.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        orders = await self._load_orders(list(numbers))
        orders.sort(key=lambda o: o.placed_at, reverse=True)
        return orders

    async def check_refund_eligibility(self, order_number: str) -> RefundEligibility:
        order = await self.get_order(order_number)
        if order is None:
            raise OrderNotFound(f"order {order_number} not found")
        return refund_eligibility(order, self._clock())

    async def check_cancellation(self, order_number: str) -> ActionCheck:
        order = await self._require(order_number)
        if order.status in CANCELLABLE_STATUSES:
            return ActionCheck(
                order_number=order.order_number,
                allowed=True,
                reason=f"Order is {order.status.value} and can still be cancelled.",
            )
        return ActionCheck(
            order_number=order.order_number,
            allowed=False,
            reason=_locked_reason(order, "cancelled"),
        )

    async def check_address_change(self, order_number: str) -> ActionCheck:
        order = await self._require(order_number)
        if order.status in ADDRESS_CHANGEABLE_STATUSES:
            return ActionCheck(
                order_number=order.order_number,
                allowed=True,
                reason=f"Order is {order.status.value}; the address can change.",
            )
        return ActionCheck(
            order_number=order.order_number, allowed=False, reason=_locked_reason(order, "changed")
        )

    # --- writes ----------------------------------------------------------------
    # Each write is one transaction that locks the order row (SELECT ... FOR UPDATE), so
    # concurrent writers on the same order serialize and every check sees committed state.
    # Connection-level failures surface as TransientCommerceError (the tool layer retries once;
    # the idempotency key makes that retry safe even if the first attempt committed).

    async def issue_refund(
        self,
        order_number: str,
        amount: Decimal,
        reason: str,
        *,
        created_by: RefundActor,
        idempotency_key: str,
    ) -> Refund:
        number = order_number.strip().upper()
        amount = money(amount)
        with _transient_errors():
            async with self._sessions() as session, session.begin():
                await self._lock(session, number)
                existing = (
                    await session.execute(
                        select(RefundRow).where(RefundRow.idempotency_key == idempotency_key)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    if existing.order_number != number or existing.amount != amount:
                        raise InvalidRequest(
                            "idempotency key was already used for a different refund",
                            code="idempotency_conflict",
                        )
                    return _refund(existing)
                if amount <= 0:
                    raise InvalidRequest("refund amount must be positive")
                order = (await self._load_with(session, [number]))[0]
                eligibility = refund_eligibility(order, self._clock())
                if not eligibility.eligible:
                    raise NotEligible(eligibility.explanation, code=eligibility.reason.value)
                if amount > eligibility.max_refundable:
                    raise NotEligible(
                        f"refund of {amount} exceeds the maximum refundable "
                        f"{eligibility.max_refundable}",
                        code="amount_exceeds_max",
                    )
                row = RefundRow(
                    order_number=number,
                    amount=amount,
                    reason=reason[:200],
                    created_by=created_by,
                    idempotency_key=idempotency_key,
                    created_at=self._clock(),
                )
                session.add(row)
                await session.flush()
                return _refund(row)

    async def cancel_order(self, order_number: str, *, idempotency_key: str) -> Order:
        number = order_number.strip().upper()
        with _transient_errors():
            async with self._sessions() as session, session.begin():
                row = await self._lock(session, number)
                if await self._replayed(session, idempotency_key, "cancel_order", number):
                    return (await self._load_with(session, [number]))[0]
                order = (await self._load_with(session, [number]))[0]
                if order.status not in CANCELLABLE_STATUSES:
                    raise NotEligible(_locked_reason(order, "cancelled"), code="not_cancellable")
                now = self._clock()
                row.status = OrderStatus.CANCELLED.value
                row.cancelled_at = now
                row.updated_at = now
                owed = money(order.total - order.refunded_total)
                if owed > 0:
                    session.add(
                        RefundRow(
                            order_number=number,
                            amount=owed,
                            reason="cancellation",
                            created_by="system",
                            idempotency_key=f"{idempotency_key}:cancel"[:80],
                            created_at=now,
                        )
                    )
                session.add(
                    CommerceOperationRow(
                        idempotency_key=idempotency_key,
                        operation="cancel_order",
                        order_number=number,
                    )
                )
                await session.flush()
                return (await self._load_with(session, [number]))[0]

    async def update_shipping_address(
        self, order_number: str, address: Address, *, idempotency_key: str
    ) -> Order:
        number = order_number.strip().upper()
        if address.country != "US" or address.state not in US_STATE_CODES:
            raise InvalidRequest("only US addresses with a valid state code are supported")
        with _transient_errors():
            async with self._sessions() as session, session.begin():
                row = await self._lock(session, number)
                if await self._replayed(
                    session, idempotency_key, "update_shipping_address", number
                ):
                    return (await self._load_with(session, [number]))[0]
                if OrderStatus(row.status) not in ADDRESS_CHANGEABLE_STATUSES:
                    order = (await self._load_with(session, [number]))[0]
                    raise NotEligible(_locked_reason(order, "changed"), code="address_locked")
                row.shipping_address = address.model_dump()
                row.updated_at = self._clock()
                session.add(
                    CommerceOperationRow(
                        idempotency_key=idempotency_key,
                        operation="update_shipping_address",
                        order_number=number,
                    )
                )
                await session.flush()
                return (await self._load_with(session, [number]))[0]

    # --- helpers --------------------------------------------------------------

    async def _require(self, order_number: str) -> Order:
        order = await self.get_order(order_number)
        if order is None:
            raise OrderNotFound(f"order {order_number} not found")
        return order

    async def _lock(self, session: AsyncSession, number: str) -> OrderRow:
        row = (
            await session.execute(
                select(OrderRow).where(OrderRow.order_number == number).with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            raise OrderNotFound(f"order {number} not found")
        return row

    async def _replayed(self, session: AsyncSession, key: str, operation: str, number: str) -> bool:
        """True when this idempotency key already ran the same operation on the same order."""
        prior = await session.get(CommerceOperationRow, key)
        if prior is None:
            return False
        if prior.operation != operation or prior.order_number != number:
            raise InvalidRequest(
                "idempotency key was already used for a different operation",
                code="idempotency_conflict",
            )
        return True

    async def _load_orders(self, numbers: list[str]) -> list[Order]:
        async with self._sessions() as session:
            return await self._load_with(session, numbers)

    async def _load_with(self, session: AsyncSession, numbers: list[str]) -> list[Order]:
        if not numbers:
            return []
        order_rows = (
            (await session.execute(select(OrderRow).where(OrderRow.order_number.in_(numbers))))
            .scalars()
            .all()
        )
        line_rows = (
            (
                await session.execute(
                    select(OrderLineRow)
                    .where(OrderLineRow.order_number.in_(numbers))
                    .order_by(OrderLineRow.id)
                )
            )
            .scalars()
            .all()
        )
        refund_rows = (
            (
                await session.execute(
                    select(RefundRow)
                    .where(RefundRow.order_number.in_(numbers))
                    .order_by(RefundRow.id)
                )
            )
            .scalars()
            .all()
        )
        lines: dict[str, list[OrderLine]] = {}
        for lr in line_rows:
            lines.setdefault(lr.order_number, []).append(
                OrderLine(
                    sku=lr.sku,
                    name=lr.name,
                    quantity=lr.quantity,
                    unit_price=lr.unit_price,
                    final_sale=lr.final_sale,
                )
            )
        refunds: dict[str, list[Refund]] = {}
        for rr in refund_rows:
            refunds.setdefault(rr.order_number, []).append(_refund(rr))
        out = []
        for row in order_rows:
            order_refunds = refunds.get(row.order_number, [])
            out.append(
                Order(
                    order_number=row.order_number,
                    customer_id=row.customer_id,
                    status=OrderStatus(row.status),
                    lines=lines.get(row.order_number, []),
                    shipping_method=row.shipping_method,  # type: ignore[arg-type]
                    shipping_fee=row.shipping_fee,
                    total=row.total,
                    refunded_total=money(sum((r.amount for r in order_refunds), Decimal("0"))),
                    shipping_address=Address.model_validate(row.shipping_address),
                    carrier=row.carrier,
                    tracking_number=row.tracking_number,
                    placed_at=row.placed_at,
                    shipped_at=row.shipped_at,
                    delivered_at=row.delivered_at,
                    cancelled_at=row.cancelled_at,
                    refunds=order_refunds,
                )
            )
        return out


def refund_eligibility(order: Order, now: datetime) -> RefundEligibility:
    """Pure policy function (P-RETURN-WINDOW, P-FINAL-SALE, P-REFUND-AMOUNT)."""

    def result(
        reason: EligibilityReason,
        explanation: str,
        *,
        max_refundable: Decimal | None = None,
        window_ends_at: datetime | None = None,
    ) -> RefundEligibility:
        eligible = reason is EligibilityReason.ELIGIBLE
        return RefundEligibility(
            order_number=order.order_number,
            eligible=eligible,
            reason=reason,
            max_refundable=money(max_refundable if eligible and max_refundable else 0),
            window_ends_at=window_ends_at,
            explanation=explanation,
            checked_at=now,
        )

    if order.status is OrderStatus.CANCELLED:
        return result(
            EligibilityReason.CANCELLED,
            "This order was cancelled; its payment was already refunded in full.",
        )
    if order.status is not OrderStatus.DELIVERED or order.delivered_at is None:
        return result(
            EligibilityReason.NOT_DELIVERED,
            "Refunds for returns start after the order is delivered.",
        )
    window_ends_at = order.delivered_at + RETURN_WINDOW
    if now > window_ends_at:
        return result(
            EligibilityReason.OUTSIDE_WINDOW,
            "The 30-day return window for this order has ended.",
            window_ends_at=window_ends_at,
        )
    refundable_items = money(
        sum((line.line_total for line in order.lines if not line.final_sale), Decimal("0"))
    )
    if refundable_items <= 0:
        return result(
            EligibilityReason.FINAL_SALE_ONLY,
            "Every item in this order is final sale and cannot be refunded.",
            window_ends_at=window_ends_at,
        )
    remaining = money(refundable_items - order.refunded_total)
    if remaining <= 0:
        return result(
            EligibilityReason.NOTHING_LEFT,
            "This order has already been refunded in full.",
            window_ends_at=window_ends_at,
        )
    return result(
        EligibilityReason.ELIGIBLE,
        f"Eligible for a refund of up to {remaining} USD "
        "(final-sale items and shipping fees are not refundable).",
        max_refundable=remaining,
        window_ends_at=window_ends_at,
    )


def _locked_reason(order: Order, verb: str) -> str:
    if order.status is OrderStatus.CANCELLED:
        return "This order is already cancelled."
    state = "was already delivered" if order.status is OrderStatus.DELIVERED else "has shipped"
    return f"This order {state} and can no longer be {verb}."


def _customer(row: CustomerRow) -> Customer:
    return Customer(id=row.id, name=row.name, email=row.email, created_at=row.created_at)


def _refund(row: RefundRow) -> Refund:
    return Refund(
        id=row.id,
        order_number=row.order_number,
        amount=row.amount,
        reason=row.reason,
        created_by=cast(RefundActor, row.created_by),
        created_at=row.created_at,
    )
