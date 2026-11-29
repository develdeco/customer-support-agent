"""Isolated database for commerce write tests.

The shared session `engine` fixture seeds one database that other tracks read. Writes would
disturb it, so these tests get their own database on the same Postgres server, reseeded before
every test (about 0.3 s). Nothing here touches the shared one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from support_agent.commerce.service import PostgresCommerceService
from support_agent.db.engine import make_engine, make_session_factory
from support_agent.db.schema import init_schema
from support_agent.seed.load import seed_commerce

DB_NAME = "commerce_writes_test"


@pytest_asyncio.fixture(scope="session")
async def isolated_engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    base = make_url(pg_url)
    admin = create_async_engine(base, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)"))
        await conn.execute(text(f"CREATE DATABASE {DB_NAME}"))
    engine = make_engine(base.set(database=DB_NAME).render_as_string(hide_password=False))
    await init_schema(engine)
    yield engine
    await engine.dispose()
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)"))
    await admin.dispose()


@pytest_asyncio.fixture
async def seeded(isolated_engine: AsyncEngine) -> AsyncEngine:
    await seed_commerce(isolated_engine)
    return isolated_engine


@pytest_asyncio.fixture
async def commerce(seeded: AsyncEngine) -> PostgresCommerceService:
    return PostgresCommerceService(make_session_factory(seeded))
