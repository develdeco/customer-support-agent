"""Retrieval test fixtures.

Integration tests here index small hand-written articles into their own database inside the
shared Testcontainers server, so the session-wide seeded help-center index stays untouched.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import date

import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from support_agent.contracts.retrieval import Article, RetrievedChunk
from support_agent.db.engine import SessionFactory, make_engine, make_session_factory
from support_agent.db.schema import init_schema
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.retrieval.index import index_articles

KB_DB = "retrieval_kb_test"


def article(article_id: str, title: str, body: str, category: str = "shipping") -> Article:
    return Article(
        id=article_id,
        slug=title.lower().replace(" ", "-"),
        title=title,
        category=category,
        updated_at=date(2026, 1, 1),
        body=body,
    )


TINY_KB = [
    article(
        "KB-101",
        "Return window",
        "## How many days\nItems can be returned within thirty days of delivery for a refund.\n\n"
        "## Return steps\nContact support with the order number to start a return.\n\n"
        "## Return conditions\nReturned items must be unused. Late returns are refused.\n\n"
        "## Return shipping\nReturns travel back to our warehouse by carrier.",
        "returns",
    ),
    article(
        "KB-102",
        "Gift card balance",
        "## Gift cards never expire\nA gift card balance stays valid forever and has no expiry.",
        "payments",
    ),
    article(
        "KB-103",
        "Kettle descaling",
        "## Descale monthly\nFill the kettle with vinegar and water, boil, then rinse thoroughly.",
        "products",
    ),
]


async def _admin_url_and_kb_url(pg_url: str) -> tuple[str, str]:
    base, _, _ = pg_url.rpartition("/")
    return f"{base}/postgres", f"{base}/{KB_DB}"


@pytest_asyncio.fixture(scope="session")
async def kb_engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    """An engine on a private database with TINY_KB indexed (min_chars=0: one chunk per section)."""
    admin_url, kb_url = await _admin_url_and_kb_url(pg_url)
    admin = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS {KB_DB}"))
        await conn.execute(text(f"CREATE DATABASE {KB_DB}"))
    eng = make_engine(kb_url)
    await init_schema(eng)
    await index_articles(eng, TINY_KB, HashEmbedder(384), min_chars=0)
    yield eng
    await eng.dispose()
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS {KB_DB} WITH (FORCE)"))
    await admin.dispose()


@pytest_asyncio.fixture
async def kb_sessions(kb_engine: AsyncEngine) -> SessionFactory:
    return make_session_factory(kb_engine)


class ReverseReranker:
    """Fake reranker: reverses the candidate order and scores them 0, 1, 2, ..."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int]] = []

    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        self.calls.append((query, len(chunks), top_k))
        ordered = list(reversed(chunks))
        return [c.model_copy(update={"score": float(i)}) for i, c in enumerate(ordered[:top_k])]
