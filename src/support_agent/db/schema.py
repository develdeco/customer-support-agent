"""Schema creation and resets. No migration tool in this POC (see ADR 0005)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.db.models import Base

CONVERSATION_TABLES = (
    "retrievals",
    "tool_calls",
    "turns",
    "escalations",
    "messages",
    "conversations",
)
COMMERCE_TABLES = (
    "commerce_operations",
    "refunds",
    "order_lines",
    "orders",
    "products",
    "customers",
)
KB_TABLES = ("kb_chunks", "kb_articles")


async def init_schema(engine: AsyncEngine) -> None:
    """Create the pgvector extension and all tables (idempotent)."""
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)


async def truncate(engine: AsyncEngine, tables: tuple[str, ...]) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


async def reset_conversations(engine: AsyncEngine) -> None:
    await truncate(engine, CONVERSATION_TABLES)
