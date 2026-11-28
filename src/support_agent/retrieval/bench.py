"""Retrieval benchmark: `uv run python -m support_agent.retrieval.bench`.

Starts a throwaway pgvector Postgres (Testcontainers), indexes the help center with the real
fastembed embedder (the model downloads once into .cache/fastembed), runs the labeled queries
and prints recall@5, MRR, no-answer accuracy and search latency. Manual script: never run
inside pytest (it downloads models).
"""

from __future__ import annotations

import asyncio
import statistics
import time
from pathlib import Path

from support_agent.config import REPO_ROOT
from support_agent.contracts.retrieval import RetrievalMetrics, Retriever, SearchResponse
from support_agent.db.engine import make_engine, make_session_factory
from support_agent.db.schema import init_schema
from support_agent.retrieval.articles import load_articles
from support_agent.retrieval.embedders import FastEmbedEmbedder
from support_agent.retrieval.evaluate import evaluate_retrieval, load_queries
from support_agent.retrieval.hybrid import HybridRetriever
from support_agent.retrieval.index import index_articles

HELP_CENTER = REPO_ROOT / "data" / "help_center"
QUERIES = REPO_ROOT / "evals" / "datasets" / "v1" / "retrieval_queries.yaml"
CACHE_DIR = REPO_ROOT / ".cache" / "fastembed"


class TimedRetriever:
    """Wraps a retriever and records the wall time of every search call."""

    def __init__(self, inner: Retriever) -> None:
        self._inner = inner
        self.latencies_ms: list[float] = []

    async def search(self, query: str, k: int = 5) -> SearchResponse:
        start = time.perf_counter()
        response = await self._inner.search(query, k=k)
        self.latencies_ms.append((time.perf_counter() - start) * 1000.0)
        return response


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(pct / 100.0 * (len(ordered) - 1))))]


def format_report(metrics: RetrievalMetrics, latencies_ms: list[float]) -> str:
    na = "n/a" if metrics.no_answer_accuracy is None else f"{metrics.no_answer_accuracy:.3f}"
    lines = [
        f"queries: {metrics.answerable} answerable, {metrics.unanswerable} unanswerable (k={metrics.k})",
        f"recall@{metrics.k}: {metrics.recall_at_k:.3f}",
        f"MRR: {metrics.mrr:.3f}",
        f"no-answer accuracy: {na}",
        f"search latency p50 {statistics.median(latencies_ms):.1f} ms, "
        f"p95 {percentile(latencies_ms, 95):.1f} ms",
    ]
    return "\n".join(lines)


async def main() -> None:
    from testcontainers.community.postgres import PostgresContainer

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    embedder = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", 384, CACHE_DIR)
    with PostgresContainer("pgvector/pgvector:pg16", driver="asyncpg") as pg:
        engine = make_engine(pg.get_connection_url())
        await init_schema(engine)
        n = await index_articles(engine, load_articles(HELP_CENTER), embedder)
        print(f"indexed {n} chunks")
        retriever = TimedRetriever(HybridRetriever(make_session_factory(engine), embedder))
        metrics = await evaluate_retrieval(retriever, load_queries(Path(QUERIES)), k=5)
        print(format_report(metrics, retriever.latencies_ms))
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
