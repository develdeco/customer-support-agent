"""Write seed data to Postgres."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.db.models import CustomerRow, OrderLineRow, OrderRow, ProductRow, RefundRow
from support_agent.db.schema import COMMERCE_TABLES, CONVERSATION_TABLES, truncate
from support_agent.seed.generate import SeedData, generate


async def load_commerce(engine: AsyncEngine, data: SeedData) -> None:
    """Replace all commerce rows (and conversations, which reference customers)."""
    await truncate(engine, CONVERSATION_TABLES + COMMERCE_TABLES)
    async with engine.begin() as conn:
        await conn.execute(insert(ProductRow), [p.model_dump() for p in data.products])
        await conn.execute(insert(CustomerRow), [c.model_dump() for c in data.customers])
        await conn.execute(
            insert(OrderRow),
            [
                {
                    "order_number": o.order_number,
                    "customer_id": o.customer_id,
                    "status": o.status.value,
                    "shipping_method": o.shipping_method,
                    "shipping_fee": o.shipping_fee,
                    "total": o.total,
                    "shipping_address": o.shipping_address.model_dump(),
                    "carrier": o.carrier,
                    "tracking_number": o.tracking_number,
                    "placed_at": o.placed_at,
                    "shipped_at": o.shipped_at,
                    "delivered_at": o.delivered_at,
                    "cancelled_at": o.cancelled_at,
                    "updated_at": data.now,
                }
                for o in data.orders
            ],
        )
        await conn.execute(
            insert(OrderLineRow),
            [
                {
                    "order_number": o.order_number,
                    "sku": line.sku,
                    "name": line.name,
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "final_sale": line.final_sale,
                }
                for o in data.orders
                for line in o.lines
            ],
        )
        if data.refunds:
            await conn.execute(
                insert(RefundRow),
                [
                    {
                        "order_number": r.order_number,
                        "amount": r.amount,
                        "reason": r.reason,
                        "created_by": r.created_by,
                        "idempotency_key": None,
                        "created_at": r.created_at,
                    }
                    for r in data.refunds
                ],
            )


async def seed_commerce(engine: AsyncEngine, now: datetime | None = None) -> SeedData:
    data = generate(now or datetime.now(UTC))
    await load_commerce(engine, data)
    return data
