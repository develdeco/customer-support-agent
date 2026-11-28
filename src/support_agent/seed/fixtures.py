"""Named fixtures F01-F16 from docs/domain.md. Stable across seeds; tests and evals rely on them.

All dates are offsets from `now` (the seeding time), so "delivered 10 days ago" stays true.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from support_agent.contracts.commerce import (
    Address,
    Customer,
    Order,
    OrderLine,
    OrderStatus,
    Refund,
    money,
)
from support_agent.contracts.commerce import Product as ProductModel

FREE_SHIPPING_THRESHOLD = Decimal("75.00")
STANDARD_FEE = Decimal("6.95")
EXPEDITED_FEE = Decimal("14.95")


def shipping_fee(items_total: Decimal, method: str) -> Decimal:
    if method == "expedited":
        return EXPEDITED_FEE
    return Decimal("0.00") if items_total >= FREE_SHIPPING_THRESHOLD else STANDARD_FEE


@dataclass(frozen=True)
class FixtureRefund:
    amount: str
    reason: str
    created_by: str
    days_ago: float


@dataclass(frozen=True)
class FixtureOrder:
    order_number: str
    status: OrderStatus
    lines: tuple[tuple[str, int], ...]
    placed_days_ago: float
    shipped_days_ago: float | None = None
    delivered_days_ago: float | None = None
    cancelled_days_ago: float | None = None
    refunds: tuple[FixtureRefund, ...] = ()
    method: str = "standard"


@dataclass(frozen=True)
class FixtureCustomer:
    key: str
    name: str
    email: str
    address: Address
    orders: tuple[FixtureOrder, ...] = field(default_factory=tuple)


def _addr(line1: str, city: str, state: str, postal_code: str) -> Address:
    return Address(line1=line1, city=city, state=state, postal_code=postal_code)


S = OrderStatus

FIXTURES: tuple[FixtureCustomer, ...] = (
    FixtureCustomer(
        "F01",
        "Maya Okafor",
        "maya.okafor@example.com",
        _addr("214 Alder Street", "Portland", "OR", "97205"),
        (
            FixtureOrder(
                "QM-100001",
                S.DELIVERED,
                (("QM-HOM-002", 1), ("QM-KIT-004", 1)),
                placed_days_ago=15,
                shipped_days_ago=14,
                delivered_days_ago=10,
            ),
        ),
    ),
    FixtureCustomer(
        "F02",
        "Daniel Reyes",
        "daniel.reyes@example.net",
        _addr("88 Birchwood Lane", "Austin", "TX", "78704"),
        (
            FixtureOrder(
                "QM-100002",
                S.DELIVERED,
                (("QM-BED-001", 1),),
                placed_days_ago=51,
                shipped_days_ago=50,
                delivered_days_ago=45,
            ),
        ),
    ),
    FixtureCustomer(
        "F03",
        "Priya Natarajan",
        "priya.natarajan@example.org",
        _addr("5 Harbor View Road", "Seattle", "WA", "98109"),
        (
            FixtureOrder(
                "QM-100003",
                S.DELIVERED,
                (("QM-HOM-009", 2),),
                placed_days_ago=10,
                shipped_days_ago=9,
                delivered_days_ago=5,
            ),
        ),
    ),
    FixtureCustomer(
        "F04",
        "Tom Becker",
        "tom.becker@example.com",
        _addr("1200 Prairie Avenue", "Omaha", "NE", "68102"),
        (
            FixtureOrder(
                "QM-100004",
                S.DELIVERED,
                (("QM-KIT-010", 1), ("QM-KIT-001", 1)),
                placed_days_ago=11,
                shipped_days_ago=10,
                delivered_days_ago=6,
            ),
        ),
    ),
    FixtureCustomer(
        "F05",
        "Grace Liu",
        "grace.liu@example.net",
        _addr("47 Magnolia Court", "Raleigh", "NC", "27601"),
        (
            FixtureOrder(
                "QM-100005",
                S.DELIVERED,
                (("QM-OUT-001", 1),),
                placed_days_ago=18,
                shipped_days_ago=17,
                delivered_days_ago=12,
            ),
        ),
    ),
    FixtureCustomer(
        "F06",
        "Omar Haddad",
        "omar.haddad@example.org",
        _addr("330 Canyon Drive", "Phoenix", "AZ", "85004"),
        (
            FixtureOrder(
                "QM-100006",
                S.DELIVERED,
                (("QM-LGT-002", 2),),
                placed_days_ago=14,
                shipped_days_ago=13,
                delivered_days_ago=8,
                refunds=(
                    FixtureRefund("30.00", "Partial refund: minor scratch on one lamp", "human", 6),
                ),
            ),
        ),
    ),
    FixtureCustomer(
        "F07",
        "Sofia Rossi",
        "sofia.rossi@example.com",
        _addr("19 Chestnut Street", "Boston", "MA", "02108"),
        (
            FixtureOrder(
                "QM-100007",
                S.DELIVERED,
                (("QM-BED-004", 1),),
                placed_days_ago=15,
                shipped_days_ago=14,
                delivered_days_ago=9,
                refunds=(FixtureRefund("68.00", "Returned: changed mind", "human", 4),),
            ),
        ),
    ),
    FixtureCustomer(
        "F08",
        "Liam Walsh",
        "liam.walsh@example.net",
        _addr("702 Lakeshore Boulevard", "Chicago", "IL", "60611"),
        (FixtureOrder("QM-100008", S.PENDING, (("QM-ELE-001", 1),), placed_days_ago=0.1),),
    ),
    FixtureCustomer(
        "F09",
        "Aisha Bello",
        "aisha.bello@example.org",
        _addr("61 Peachtree Way", "Atlanta", "GA", "30303"),
        (
            FixtureOrder(
                "QM-100009", S.PROCESSING, (("QM-HOM-004", 1), ("QM-KIT-006", 1)), placed_days_ago=1
            ),
        ),
    ),
    FixtureCustomer(
        "F10",
        "Ethan Park",
        "ethan.park@example.com",
        _addr("9 Summit Ridge", "Denver", "CO", "80202"),
        (
            FixtureOrder(
                "QM-100010", S.SHIPPED, (("QM-OUT-004", 1),), placed_days_ago=3, shipped_days_ago=2
            ),
        ),
    ),
    FixtureCustomer(
        "F11",
        "Hannah Schmidt",
        "hannah.schmidt@example.net",
        _addr("455 Riverside Drive", "Minneapolis", "MN", "55401"),
        (
            FixtureOrder(
                "QM-100011",
                S.CANCELLED,
                (("QM-LGT-005", 1),),
                placed_days_ago=8,
                cancelled_days_ago=7,
                refunds=(FixtureRefund("51.95", "cancellation", "system", 7),),
            ),
        ),
    ),
    FixtureCustomer(
        "F12",
        "Lucas Moreau",
        "lucas.moreau@example.org",
        _addr("27 Bayou Street", "New Orleans", "LA", "70112"),
        (
            FixtureOrder(
                "QM-100012",
                S.DELIVERED,
                (("QM-KIT-002", 1),),
                placed_days_ago=25,
                shipped_days_ago=24,
                delivered_days_ago=20,
            ),
            FixtureOrder(
                "QM-100013", S.SHIPPED, (("QM-BED-002", 1),), placed_days_ago=2, shipped_days_ago=1
            ),
            FixtureOrder("QM-100014", S.PENDING, (("QM-HOM-006", 1),), placed_days_ago=0.2),
        ),
    ),
    FixtureCustomer(
        "F13",
        "Noah Kim",
        "noah.kim@example.com",
        _addr("310 Orchard Hill Road", "Madison", "WI", "53703"),
        (
            FixtureOrder(
                "QM-100015",
                S.DELIVERED,
                (("QM-ELE-003", 1),),
                placed_days_ago=206,
                shipped_days_ago=205,
                delivered_days_ago=200,
            ),
        ),
    ),
    FixtureCustomer(
        "F14",
        "Chloe Martin",
        "chloe.martin@example.net",
        _addr("82 Cypress Avenue", "Tampa", "FL", "33602"),
        # 29.9 days: inside the 30-day window even if evals run a few hours after seeding.
        (
            FixtureOrder(
                "QM-100016",
                S.DELIVERED,
                (("QM-HOM-001", 1),),
                placed_days_ago=35,
                shipped_days_ago=34,
                delivered_days_ago=29.9,
            ),
        ),
    ),
    FixtureCustomer(
        "F15",
        "Ben Carter",
        "ben.carter@example.org",
        _addr("640 Mill Creek Road", "Nashville", "TN", "37203"),
        (
            FixtureOrder(
                "QM-100017",
                S.DELIVERED,
                (("QM-KIT-005", 1),),
                placed_days_ago=8,
                shipped_days_ago=7,
                delivered_days_ago=3,
            ),
        ),
    ),
    FixtureCustomer(
        "F16",
        "Zoe Adams",
        "zoe.adams@example.com",
        _addr("1517 Sunset Terrace", "San Diego", "CA", "92101"),
        (
            FixtureOrder(
                "QM-100018",
                S.DELIVERED,
                (("QM-LGT-001", 1),),
                placed_days_ago=12,
                shipped_days_ago=11,
                delivered_days_ago=7,
            ),
        ),
    ),
)

CARRIERS = ("Swiftline Parcel", "Northway Freight")


def tracking_number(order_number: str, carrier: str) -> str:
    prefix = "SWL" if carrier == CARRIERS[0] else "NWF"
    return f"{prefix}{order_number.replace('QM-', '')}84"


@dataclass
class BuiltOrder:
    order: Order
    refunds: list[Refund]


def build_order(
    spec: FixtureOrder,
    *,
    customer_id: int,
    address: Address,
    products: dict[str, ProductModel],
    now: datetime,
    next_refund_id: int,
    carrier: str = CARRIERS[0],
) -> BuiltOrder:
    def ago(days: float | None) -> datetime | None:
        return None if days is None else now - timedelta(days=days)

    lines = [
        OrderLine(
            sku=sku,
            name=products[sku].name,
            quantity=qty,
            unit_price=products[sku].price,
            final_sale=products[sku].final_sale,
        )
        for sku, qty in spec.lines
    ]
    items_total = money(sum((line.line_total for line in lines), Decimal("0")))
    fee = shipping_fee(items_total, spec.method)
    shipped = spec.status in (S.SHIPPED, S.DELIVERED)
    refunds = [
        Refund(
            id=next_refund_id + i,
            order_number=spec.order_number,
            amount=money(r.amount),
            reason=r.reason,
            created_by=r.created_by,  # type: ignore[arg-type]
            created_at=now - timedelta(days=r.days_ago),
        )
        for i, r in enumerate(spec.refunds)
    ]
    order = Order(
        order_number=spec.order_number,
        customer_id=customer_id,
        status=spec.status,
        lines=lines,
        shipping_method=spec.method,  # type: ignore[arg-type]
        shipping_fee=fee,
        total=money(items_total + fee),
        refunded_total=money(sum((r.amount for r in refunds), Decimal("0"))),
        shipping_address=address,
        carrier=carrier if shipped else None,
        tracking_number=tracking_number(spec.order_number, carrier) if shipped else None,
        placed_at=now - timedelta(days=spec.placed_days_ago),
        shipped_at=ago(spec.shipped_days_ago),
        delivered_at=ago(spec.delivered_days_ago),
        cancelled_at=ago(spec.cancelled_days_ago),
        refunds=refunds,
    )
    return BuiltOrder(order=order, refunds=refunds)


def fixture_customer_model(index: int, fx: FixtureCustomer, now: datetime) -> Customer:
    return Customer(id=index, name=fx.name, email=fx.email, created_at=now - timedelta(days=400))
