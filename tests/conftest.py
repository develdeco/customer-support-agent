"""Shared fixtures. Integration tests use a throwaway Postgres 16 + pgvector via Testcontainers
and never touch the network beyond the local Docker daemon (fake chat model, hash embedder)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.config import REPO_ROOT, Settings
from support_agent.db.engine import make_engine
from support_agent.db.schema import init_schema, reset_conversations
from support_agent.retrieval.articles import load_articles
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.retrieval.index import index_articles
from support_agent.seed.load import seed_commerce

HELP_CENTER = REPO_ROOT / "data" / "help_center"


def _docker_available() -> bool:
    try:
        import docker  # type: ignore[import-untyped]

        docker.from_env(timeout=5).ping()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    if not _docker_available():
        pytest.skip("Docker is not available for Testcontainers")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("pgvector/pgvector:pg16", driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest_asyncio.fixture(scope="session")
async def engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(pg_url)
    await init_schema(eng)
    await seed_commerce(eng)
    await index_articles(eng, load_articles(HELP_CENTER), HashEmbedder(384))
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def clean_conversations(engine: AsyncEngine) -> AsyncEngine:
    await reset_conversations(engine)
    return engine


@pytest.fixture
def settings(pg_url: str) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=pg_url,
        llm_provider="fake",
        router_model="fake-router",
        resolver_model="fake-resolver",
        embedder="hash",
        tool_retry_backoff_seconds=0.0,
        web_dist_dir=Path("does-not-exist"),
    )
