"""Deterministic seed data: the named fixtures plus bulk customers and orders."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from support_agent.contracts.commerce import (
    Address,
    Customer,
    Order,
    OrderStatus,
    Product,
    Refund,
    money,
)
from support_agent.seed.catalog import product_index, products
from support_agent.seed.fixtures import (
    CARRIERS,
    FIXTURES,
    FixtureOrder,
    FixtureRefund,
    build_order,
    fixture_customer_model,
    shipping_fee,
)

SEED = 20261128
TOTAL_CUSTOMERS = 200
TOTAL_ORDERS = 600

_FIRST = [
    "Alex",
    "Jordan",
    "Taylor",
    "Morgan",
    "Casey",
    "Riley",
    "Avery",
    "Quinn",
    "Harper",
    "Rowan",
    "Emery",
    "Finley",
    "Sage",
    "Reese",
    "Dakota",
    "Skyler",
    "Parker",
    "Hayden",
    "Elliot",
    "Marlowe",
    "Jamie",
    "Kendall",
    "Blair",
    "Remy",
    "Sasha",
    "Robin",
    "Drew",
    "Logan",
    "Peyton",
    "Cameron",
    "Ari",
    "Noel",
    "Lane",
    "Shay",
    "Tatum",
    "Wren",
    "Ellis",
    "Jules",
    "Kai",
    "Rory",
]
_LAST = [
    "Abbott",
    "Barnes",
    "Calloway",
    "Dorsey",
    "Ellison",
    "Fairbanks",
    "Gallagher",
    "Holloway",
    "Ingram",
    "Jarvis",
    "Kessler",
    "Lindqvist",
    "Marchetti",
    "Novak",
    "Oyelaran",
    "Pemberton",
    "Quintero",
    "Rasmussen",
    "Sandoval",
    "Thorne",
    "Underhill",
    "Vasquez",
    "Whitlock",
    "Yamada",
    "Zimmerman",
    "Achebe",
    "Brennan",
    "Castellano",
    "Delacroix",
    "Eriksen",
]
_STREETS = (
    "Maple Street",
    "Cedar Avenue",
    "Elm Court",
    "Willow Lane",
    "Spruce Road",
    "Aspen Drive",
    "Juniper Way",
    "Hawthorn Boulevard",
    "Sycamore Place",
    "Linden Terrace",
)
_CITIES = (
    ("Sacramento", "CA", "958"),
    ("Columbus", "OH", "432"),
    ("Richmond", "VA", "232"),
    ("Albany", "NY", "122"),
    ("Boise", "ID", "837"),
    ("Tucson", "AZ", "857"),
    ("Charleston", "SC", "294"),
    ("Des Moines", "IA", "503"),
    ("Salt Lake City", "UT", "841"),
    ("Burlington", "VT", "054"),
    ("Santa Fe", "NM", "875"),
    ("Spokane", "WA", "992"),
)
_DOMAINS = ("example.com", "example.net", "example.org")

S = OrderStatus
_STATUS_WEIGHTS = (
    (S.PENDING, 8),
    (S.PROCESSING, 10),
    (S.SHIPPED, 15),
    (S.DELIVERED, 60),
    (S.CANCELLED, 7),
)


@dataclass
class SeedData:
    now: datetime
    products: list[Product]
    customers: list[Customer]
    orders: list[Order]
    refunds: list[Refund]
    fixture_keys: dict[str, int]  # fixture key -> customer id


def _address(rng: random.Random) -> Address:
    city, state, zip3 = rng.choice(_CITIES)
    return Address(
        line1=f"{rng.randint(10, 9999)} {rng.choice(_STREETS)}",
        city=city,
        state=state,
        postal_code=f"{zip3}{rng.randint(0, 99):02d}",
    )


def _bulk_order_spec(rng: random.Random, number: str, skus: list[str]) -> FixtureOrder:
    status = rng.choices([s for s, _ in _STATUS_WEIGHTS], [w for _, w in _STATUS_WEIGHTS])[0]
    lines = tuple(
        (sku, rng.choice((1, 1, 1, 2)))
        for sku in rng.sample(skus, k=rng.choice((1, 1, 2, 2, 3, 4)))
    )
    method = "expedited" if rng.random() < 0.1 else "standard"
    if status is S.PENDING:
        return FixtureOrder(
            number, status, lines, placed_days_ago=rng.uniform(0.02, 1.0), method=method
        )
    if status is S.PROCESSING:
        return FixtureOrder(
            number, status, lines, placed_days_ago=rng.uniform(0.5, 2.5), method=method
        )
    if status is S.SHIPPED:
        shipped = rng.uniform(0.5, 5)
        return FixtureOrder(
            number,
            status,
            lines,
            placed_days_ago=shipped + rng.uniform(0.5, 1.5),
            shipped_days_ago=shipped,
            method=method,
        )
    if status is S.CANCELLED:
        placed = rng.uniform(2, 90)
        return FixtureOrder(
            number,
            status,
            lines,
            placed_days_ago=placed,
            cancelled_days_ago=placed - rng.uniform(0.05, 1.0),
            method=method,
        )
    delivered = rng.uniform(1, 120)
    shipped = delivered + rng.uniform(2, 7)
    return FixtureOrder(
        number,
        status,
        lines,
        placed_days_ago=shipped + rng.uniform(0.5, 1.5),
        shipped_days_ago=shipped,
        delivered_days_ago=delivered,
        method=method,
    )


def generate(now: datetime) -> SeedData:
    rng = random.Random(SEED)
    catalog = products()
    index = product_index()
    skus = sorted(index)

    customers: list[Customer] = []
    addresses: dict[int, Address] = {}
    orders: list[Order] = []
    refunds: list[Refund] = []
    fixture_keys: dict[str, int] = {}

    for i, fx in enumerate(FIXTURES, start=1):
        customers.append(fixture_customer_model(i, fx, now))
        addresses[i] = fx.address
        fixture_keys[fx.key] = i
        for spec in fx.orders:
            built = build_order(
                spec,
                customer_id=i,
                address=fx.address,
                products=index,
                now=now,
                next_refund_id=len(refunds) + 1,
            )
            orders.append(built.order)
            refunds.extend(built.refunds)

    used_emails = {c.email for c in customers}
    for cid in range(len(customers) + 1, TOTAL_CUSTOMERS + 1):
        first, last = rng.choice(_FIRST), rng.choice(_LAST)
        email = f"{first.lower()}.{last.lower()}{cid}@{rng.choice(_DOMAINS)}"
        assert email not in used_emails
        used_emails.add(email)
        customers.append(
            Customer(
                id=cid,
                name=f"{first} {last}",
                email=email,
                created_at=now - timedelta(days=rng.uniform(30, 900)),
            )
        )
        addresses[cid] = _address(rng)

    bulk_ids = [c.id for c in customers if c.id > len(FIXTURES)]
    first_bulk_number = 100001 + len(orders)
    for n in range(first_bulk_number, 100001 + TOTAL_ORDERS):
        number = f"QM-{n}"
        cid = rng.choice(bulk_ids)
        spec = _bulk_order_spec(rng, number, skus)
        if spec.status is S.CANCELLED:
            spec = _with_cancellation_refund(spec, index)
        elif spec.status is S.DELIVERED and rng.random() < 0.1:
            spec = _with_partial_refund(spec, index, rng)
        built = build_order(
            spec,
            customer_id=cid,
            address=addresses[cid],
            products=index,
            now=now,
            next_refund_id=len(refunds) + 1,
            carrier=rng.choice(CARRIERS),
        )
        orders.append(built.order)
        refunds.extend(built.refunds)

    return SeedData(
        now=now,
        products=catalog,
        customers=customers,
        orders=orders,
        refunds=refunds,
        fixture_keys=fixture_keys,
    )


def _items_total(spec: FixtureOrder, index: dict[str, Product]) -> Decimal:
    return money(sum((index[s].price * q for s, q in spec.lines), Decimal("0")))


def _with_cancellation_refund(spec: FixtureOrder, index: dict[str, Product]) -> FixtureOrder:
    items = _items_total(spec, index)
    total = money(items + shipping_fee(items, spec.method))
    assert spec.cancelled_days_ago is not None
    refund = FixtureRefund(str(total), "cancellation", "system", spec.cancelled_days_ago)
    return FixtureOrder(
        spec.order_number,
        spec.status,
        spec.lines,
        spec.placed_days_ago,
        cancelled_days_ago=spec.cancelled_days_ago,
        refunds=(refund,),
        method=spec.method,
    )


def _with_partial_refund(
    spec: FixtureOrder, index: dict[str, Product], rng: random.Random
) -> FixtureOrder:
    refundable = money(
        sum((index[s].price * q for s, q in spec.lines if not index[s].final_sale), Decimal("0"))
    )
    if refundable <= 0:
        return spec
    amount = money(refundable * Decimal(rng.choice(("0.2", "0.25", "0.5"))))
    assert spec.delivered_days_ago is not None
    refund = FixtureRefund(
        str(amount),
        "Partial refund approved by support",
        "human",
        max(spec.delivered_days_ago - 1, 0.1),
    )
    return FixtureOrder(
        spec.order_number,
        spec.status,
        spec.lines,
        spec.placed_days_ago,
        shipped_days_ago=spec.shipped_days_ago,
        delivered_days_ago=spec.delivered_days_ago,
        refunds=(refund,),
        method=spec.method,
    )
