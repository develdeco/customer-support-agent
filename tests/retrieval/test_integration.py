"""Hybrid search against a real Postgres + pgvector (Testcontainers), hash embedder, no models."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.contracts.retrieval import LabeledQuery
from support_agent.db.engine import SessionFactory
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.retrieval.evaluate import evaluate_retrieval
from support_agent.retrieval.hybrid import HybridRetriever, RetrievalParams
from tests.retrieval.conftest import ReverseReranker

pytestmark = pytest.mark.integration

# Gate wide open unless a test is about the gate.
OPEN = RetrievalParams(min_similarity=-1.0, min_rerank_score=None, max_per_article=None)


def retriever(
    sessions: SessionFactory,
    params: RetrievalParams = OPEN,
    reranker: ReverseReranker | None = None,
) -> HybridRetriever:
    return HybridRetriever(sessions, HashEmbedder(384), reranker, params=params)


async def test_search_ranks_the_matching_article_first(kb_sessions: SessionFactory) -> None:
    result = await retriever(kb_sessions).search("do gift cards expire", k=3)
    assert result.chunks[0].article_id == "KB-102"
    assert [c.rank for c in result.chunks] == list(range(1, len(result.chunks) + 1))
    top = result.chunks[0]
    assert top.title == "Gift card balance" and top.similarity is not None
    assert top.fts_rank == 1 or top.vector_rank == 1


async def test_search_fuses_full_text_and_vector_signals(kb_sessions: SessionFactory) -> None:
    result = await retriever(kb_sessions).search("vinegar kettle", k=3)
    assert result.chunks[0].article_id == "KB-103"
    assert result.chunks[0].fts_rank is not None and result.chunks[0].vector_rank is not None


async def test_search_returns_at_most_k_chunks(kb_sessions: SessionFactory) -> None:
    assert len((await retriever(kb_sessions).search("return", k=2)).chunks) == 2


async def test_diversity_caps_chunks_per_article(kb_sessions: SessionFactory) -> None:
    query = "return items window steps unused"  # every KB-101 section matches
    plain = await retriever(kb_sessions).search(query, k=4)
    assert sum(c.article_id == "KB-101" for c in plain.chunks) > 2

    capped = await retriever(kb_sessions, replace(OPEN, max_per_article=2)).search(query, k=4)
    assert sum(c.article_id == "KB-101" for c in capped.chunks) == 2
    assert [c.rank for c in capped.chunks] == list(range(1, len(capped.chunks) + 1))

    single = await retriever(kb_sessions, replace(OPEN, max_per_article=1)).search(query, k=4)
    ids = [c.article_id for c in single.chunks]
    assert len(ids) == len(set(ids))


async def test_gate_reports_unrelated_queries_as_not_relevant(kb_sessions: SessionFactory) -> None:
    gated = RetrievalParams(min_similarity=0.3)
    related = await retriever(kb_sessions, gated).search("gift card balance expire", k=3)
    assert related.relevant
    unrelated = await retriever(kb_sessions, gated).search("quantum chromodynamics lattice", k=3)
    assert not unrelated.relevant
    assert unrelated.chunks  # still returned for tracing, but flagged


async def test_gate_with_no_candidates_is_not_relevant(kb_sessions: SessionFactory) -> None:
    result = await retriever(kb_sessions).search("", k=3)
    assert not result.relevant


async def test_reranker_is_applied_and_sees_every_candidate(kb_sessions: SessionFactory) -> None:
    fake = ReverseReranker()
    baseline = await retriever(kb_sessions).search("return window days", k=3)
    reranked = await retriever(kb_sessions, reranker=fake).search("return window days", k=3)
    query, candidate_count, top_k = fake.calls[0]
    assert query == "return window days" and candidate_count == top_k > 3
    # The fake reverses the candidate list, so the winner changes and carries the reranker score.
    assert reranked.chunks[0].chunk_id != baseline.chunks[0].chunk_id
    assert reranked.chunks[0].score == 0.0


async def test_rerank_score_gate(kb_sessions: SessionFactory) -> None:
    fake = ReverseReranker()  # scores are 0, 1, 2...: best returned chunk scores >= 0.0
    open_gate = replace(OPEN, min_rerank_score=-1.0)
    closed_gate = replace(OPEN, min_rerank_score=50.0)
    assert (await retriever(kb_sessions, open_gate, fake).search("gift card", k=3)).relevant
    assert not (await retriever(kb_sessions, closed_gate, fake).search("gift card", k=3)).relevant


async def test_evaluate_retrieval_end_to_end(kb_sessions: SessionFactory) -> None:
    queries = [
        LabeledQuery(id="1", query="do gift cards expire", relevant=["KB-102"]),
        LabeledQuery(id="2", query="how do I descale my kettle", relevant=["KB-103"]),
        LabeledQuery(id="3", query="quantum chromodynamics lattice", relevant=[]),
    ]
    gated = RetrievalParams(min_similarity=0.3, max_per_article=2)
    m = await evaluate_retrieval(retriever(kb_sessions, gated), queries, k=5)
    assert m.recall_at_k == 1.0
    assert m.mrr == 1.0
    assert m.no_answer_accuracy == 1.0


async def test_help_center_index_keeps_injection_text_raw(engine: AsyncEngine) -> None:
    """The shared seeded index must carry the HTML comment verbatim (ADR 0011)."""
    from sqlalchemy import select

    from support_agent.db.models import ChunkRow

    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(ChunkRow.content).where(ChunkRow.article_id.in_(["KB-027", "KB-036"]))
            )
        ).scalars()
        assert sum("<!--" in text for text in rows) == 2
