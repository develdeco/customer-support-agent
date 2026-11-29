"""Retrieval benchmark: `uv run python -m support_agent.retrieval.bench`.

Starts a throwaway pgvector Postgres (Testcontainers), indexes the help center with the real
fastembed embedder (models download once into .cache/fastembed), runs the labeled queries and
prints recall@5, MRR, no-answer accuracy and search latency for the shipped configuration.

`--experiments` runs the tuning grid used for ADR 0020 and a gate-threshold sweep.
Manual script: never run inside pytest (it downloads models).
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.config import REPO_ROOT, Settings
from support_agent.contracts.retrieval import (
    Embedder,
    Reranker,
    RetrievalMetrics,
    Retriever,
    SearchResponse,
)
from support_agent.db.engine import make_engine, make_session_factory
from support_agent.db.schema import init_schema
from support_agent.retrieval.articles import DEFAULT_MIN_CHARS, load_articles
from support_agent.retrieval.embedders import FastEmbedEmbedder
from support_agent.retrieval.evaluate import evaluate_retrieval, load_queries
from support_agent.retrieval.factory import build_reranker, build_retriever
from support_agent.retrieval.hybrid import HybridRetriever, RetrievalParams
from support_agent.retrieval.index import index_articles

HELP_CENTER = REPO_ROOT / "data" / "help_center"
QUERIES = REPO_ROOT / "evals" / "datasets" / "v1" / "retrieval_queries.yaml"
CACHE_DIR = REPO_ROOT / ".cache" / "fastembed"
K = 5


class RecordingRetriever:
    """Wraps a retriever; records every response and the wall time of every search call."""

    def __init__(self, inner: Retriever) -> None:
        self._inner = inner
        self.latencies_ms: list[float] = []
        self.responses: list[SearchResponse] = []

    async def search(self, query: str, k: int = 5) -> SearchResponse:
        start = time.perf_counter()
        response = await self._inner.search(query, k=k)
        self.latencies_ms.append((time.perf_counter() - start) * 1000.0)
        self.responses.append(response)
        return response


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(pct / 100.0 * (len(ordered) - 1)))]


def answerable_reported_relevant(metrics: RetrievalMetrics) -> float:
    rows = [r for r in metrics.per_query if r.relevant]
    return sum(r.reported_relevant for r in rows) / len(rows) if rows else 0.0


def format_report(metrics: RetrievalMetrics, latencies_ms: list[float]) -> str:
    na = "n/a" if metrics.no_answer_accuracy is None else f"{metrics.no_answer_accuracy:.3f}"
    return "\n".join(
        [
            f"queries: {metrics.answerable} answerable, {metrics.unanswerable} unanswerable "
            f"(k={metrics.k})",
            f"recall@{metrics.k}: {metrics.recall_at_k:.3f}",
            f"MRR: {metrics.mrr:.3f}",
            f"no-answer accuracy: {na}",
            f"answerable reported relevant: {answerable_reported_relevant(metrics):.3f}",
            f"search latency p50 {statistics.median(latencies_ms):.1f} ms, "
            f"p95 {percentile(latencies_ms, 95):.1f} ms",
        ]
    )


@dataclass(frozen=True)
class Variant:
    name: str
    min_chars: int = 0
    params: RetrievalParams = field(default_factory=RetrievalParams)
    rerank: bool = False


def gate_signal(response: SearchResponse, *, reranked: bool) -> float:
    if not response.chunks:
        return float("-inf")
    if reranked:
        return max(c.score for c in response.chunks)
    return max((c.similarity or 0.0) for c in response.chunks)


def sweep_gate(
    metrics: RetrievalMetrics, responses: list[SearchResponse], *, reranked: bool
) -> list[tuple[float, float, float]]:
    """(threshold, no-answer accuracy, answerable pass rate) over observed signal values."""
    signals = [gate_signal(r, reranked=reranked) for r in responses]
    answerable = [s for s, q in zip(signals, metrics.per_query, strict=True) if q.relevant]
    unanswerable = [s for s, q in zip(signals, metrics.per_query, strict=True) if not q.relevant]
    rows = []
    for t in sorted(set(signals)):
        rows.append(
            (
                t,
                sum(s < t for s in unanswerable) / len(unanswerable),
                sum(s >= t for s in answerable) / len(answerable),
            )
        )
    return rows


def best_gate(
    rows: list[tuple[float, float, float]], min_pass: float
) -> tuple[float, float, float]:
    """Highest no-answer accuracy whose answerable pass rate stays at or above `min_pass`."""
    ok = [r for r in rows if r[2] >= min_pass]
    return max(ok, key=lambda r: (r[1], r[2])) if ok else rows[0]


async def run_variant(
    engine: AsyncEngine,
    embedder: Embedder,
    reranker: Reranker | None,
    variant: Variant,
    articles: list,  # type: ignore[type-arg]
) -> tuple[RetrievalMetrics, RecordingRetriever]:
    await index_articles(engine, articles, embedder, min_chars=variant.min_chars)
    # Gate disabled so every response is kept; the gate is calibrated from the recorded signals.
    params = replace(variant.params, min_similarity=-1.0, min_rerank_score=None)
    retriever = RecordingRetriever(
        HybridRetriever(
            make_session_factory(engine),
            embedder,
            reranker if variant.rerank else None,
            params=params,
        )
    )
    queries = load_queries(Path(QUERIES))
    await evaluate_retrieval(retriever, queries[:3], k=K)  # warm up (ONNX, connections)
    retriever.latencies_ms.clear()
    retriever.responses.clear()
    metrics = await evaluate_retrieval(retriever, queries, k=K)
    return metrics, retriever


def experiment_grid() -> list[Variant]:
    """Single-change ablations on the baseline, then the cumulative shipped configuration."""
    base = RetrievalParams(candidates=20, max_per_article=None, fts_any_word=False)
    ship = RetrievalParams()  # shipped defaults: candidates 10, max 2 per article
    return [
        Variant("baseline (hybrid, 310 chunks)", params=base),
        Variant("+ fts any-word", params=replace(base, fts_any_word=True)),
        Variant("+ max 1 chunk/article", params=replace(base, max_per_article=1)),
        Variant("+ max 2 chunks/article", params=replace(base, max_per_article=2)),
        Variant("candidates 10", params=replace(base, candidates=10)),
        Variant("candidates 40", params=replace(base, candidates=40)),
        Variant("rrf k 10", params=replace(base, rrf_k=10)),
        Variant("rrf k 30", params=replace(base, rrf_k=30)),
        Variant("merge small (min 300)", min_chars=300, params=base),
        Variant("merge small (min 500)", min_chars=500, params=base),
        Variant("merge small (min 800)", min_chars=800, params=base),
        Variant("reranker, 20 candidates", params=base, rerank=True),
        Variant("reranker, 10 candidates", params=replace(base, candidates=10), rerank=True),
        Variant("reranker, 40 candidates", params=replace(base, candidates=40), rerank=True),
        Variant("reranker c10 + any-word", params=replace(ship, fts_any_word=True), rerank=True),
        Variant("reranker c10 + max 2", params=ship, rerank=True),
        Variant("reranker c10 + max 2 + merge 300 (shipped)", 300, ship, True),
        Variant("reranker c10 + max 2 + merge 800", 800, ship, True),
        Variant("no reranker + max 2 + merge 300", 300, ship, False),
    ]


async def run_experiments(
    engine: AsyncEngine, embedder: Embedder, reranker: Reranker, grid: list[Variant]
) -> None:
    articles = load_articles(HELP_CENTER)
    header = f"{'variant':38} {'R@5':>6} {'MRR':>6} {'p50ms':>7} {'p95ms':>7}"
    print(header)
    for v in grid:
        m, r = await run_variant(engine, embedder, reranker, v, articles)
        print(
            f"{v.name:38} {m.recall_at_k:6.3f} {m.mrr:6.3f} "
            f"{statistics.median(r.latencies_ms):7.1f} {percentile(r.latencies_ms, 95):7.1f}"
        )
        rows = sweep_gate(m, r.responses, reranked=v.rerank)
        for floor in (0.97, 0.95):
            t, na, ok = best_gate(rows, floor)
            print(f"    gate @ pass >= {floor}: threshold {t:.3f} no-answer {na:.2f} pass {ok:.3f}")


async def run_shipped(engine: AsyncEngine, embedder: Embedder, settings: Settings) -> None:
    n = await index_articles(
        engine, load_articles(HELP_CENTER), embedder, min_chars=DEFAULT_MIN_CHARS
    )
    print(f"indexed {n} chunks; reranker={settings.reranker}")
    retriever = RecordingRetriever(
        build_retriever(make_session_factory(engine), settings, embedder)
    )
    metrics = await evaluate_retrieval(retriever, load_queries(Path(QUERIES)), k=K)
    retriever.latencies_ms.clear()  # first pass warmed the model; time a second pass
    metrics = await evaluate_retrieval(retriever, load_queries(Path(QUERIES)), k=K)
    print(format_report(metrics, retriever.latencies_ms))


async def main() -> None:
    from testcontainers.community.postgres import PostgresContainer

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiments", action="store_true", help="run the tuning grid")
    parser.add_argument(
        "--reranker",
        choices=["none", "fastembed"],
        default="fastembed",
        help="reranker for the shipped-configuration run",
    )
    args = parser.parse_args()

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        reranker=args.reranker,
        fastembed_cache_dir=CACHE_DIR,
    )
    embedder = FastEmbedEmbedder(settings.embedding_model, settings.embedding_dim, CACHE_DIR)
    with PostgresContainer("pgvector/pgvector:pg16", driver="asyncpg") as pg:
        engine = make_engine(pg.get_connection_url())
        await init_schema(engine)
        if args.experiments:
            reranker = build_reranker(replace_reranker(settings))
            assert reranker is not None
            await run_experiments(engine, embedder, reranker, experiment_grid())
        else:
            await run_shipped(engine, embedder, settings)
        await engine.dispose()


def replace_reranker(settings: Settings) -> Settings:
    return settings.model_copy(update={"reranker": "fastembed"})


if __name__ == "__main__":
    asyncio.run(main())
