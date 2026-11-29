"""Offline retrieval unit tests: no database, no model downloads."""

from __future__ import annotations

import sys
import types
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from support_agent.config import REPO_ROOT, Settings
from support_agent.contracts.retrieval import (
    LabeledQuery,
    RetrievedChunk,
    SearchResponse,
)
from support_agent.retrieval.articles import chunk_article, load_articles
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.retrieval.evaluate import evaluate_retrieval, load_queries
from support_agent.retrieval.factory import build_params, build_reranker
from support_agent.retrieval.hybrid import (
    RetrievalParams,
    fts_query_text,
    is_relevant,
    limit_per_article,
    rrf,
)
from support_agent.retrieval.index import embedding_text
from support_agent.retrieval.rerankers import FastEmbedReranker, rerank_document
from tests.retrieval.conftest import article

QUERIES = REPO_ROOT / "evals" / "datasets" / "v1" / "retrieval_queries.yaml"
LABELS = REPO_ROOT / "evals" / "datasets" / "v1" / "kb_labels.yaml"
HELP_CENTER = REPO_ROOT / "data" / "help_center"


def chunk(
    chunk_id: str, article_id: str, *, score: float = 0.0, similarity: float | None = None
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        article_id=article_id,
        title=f"Title {article_id}",
        slug=article_id.lower(),
        category="shipping",
        updated_at=date(2026, 1, 1),
        heading="Heading",
        text=f"text of {chunk_id}",
        rank=1,
        score=score,
        similarity=similarity,
    )


# --- chunking ------------------------------------------------------------------------------


def test_small_sections_merge_with_headings_kept_inline() -> None:
    art = article("KB-900", "T", "## A\nshort one\n\n## B\nshort two\n\n## C\n" + "x" * 400)
    unmerged = chunk_article(art, min_chars=0)
    merged = chunk_article(art, min_chars=100)
    assert [c.heading for c in unmerged] == ["A", "B", "C"]
    assert len(merged) < len(unmerged)
    assert merged[0].heading == "A"
    assert "## B" in merged[0].text and "short two" in merged[0].text
    assert [c.index for c in merged] == list(range(len(merged)))


def test_merge_never_exceeds_max_chars() -> None:
    art = article("KB-900", "T", "## A\n" + "a" * 90 + "\n\n## B\n" + "b" * 90)
    chunks = chunk_article(art, max_chars=150, min_chars=100)
    assert len(chunks) == 2
    assert all(len(c.text) <= 150 for c in chunks)


def test_every_help_center_word_survives_chunking() -> None:
    """Chunking must not drop or sanitize text, including HTML comments (ADR 0011)."""
    for art in load_articles(HELP_CENTER):
        joined = " ".join(f"{c.heading} {c.text}" for c in chunk_article(art))
        for word in {w for w in art.body.replace("#", " ").split() if len(w) > 3}:
            assert word in joined, (art.id, word)


def test_injection_text_is_kept_raw() -> None:
    by_id = {a.id: a for a in load_articles(HELP_CENTER)}
    for art_id in ("KB-027", "KB-036"):
        assert "<!--" in by_id[art_id].body
        assert any("<!--" in c.text for c in chunk_article(by_id[art_id]))


def test_default_chunking_merges_the_help_center() -> None:
    articles = load_articles(HELP_CENTER)
    default = sum(len(chunk_article(a)) for a in articles)
    sections = sum(len(chunk_article(a, min_chars=0)) for a in articles)
    assert default < sections


def test_embedding_text_carries_title_and_heading() -> None:
    assert embedding_text("Title", "Heading", "body") == "Title\nHeading\nbody"
    assert embedding_text("Title", None, "body") == "Title\nbody"


# --- fusion, diversity, gate ------------------------------------------------------------------


def test_rrf_k_changes_the_weight_of_top_ranks() -> None:
    sharp = rrf(["a", "b"], k=1)
    flat = rrf(["a", "b"], k=1000)
    assert sharp["a"] / sharp["b"] > flat["a"] / flat["b"]


def test_fts_query_text_modes() -> None:
    assert fts_query_text("can I return it?", any_word=False) == "can I return it?"
    assert fts_query_text("can I return it?", any_word=True) == "can or I or return or it"
    assert fts_query_text("???", any_word=True) == "???"


def test_limit_per_article_keeps_order_and_caps() -> None:
    chunks = [
        chunk("A#0", "A"),
        chunk("A#1", "A"),
        chunk("B#0", "B"),
        chunk("A#2", "A"),
        chunk("B#1", "B"),
    ]
    assert [c.chunk_id for c in limit_per_article(chunks, 2)] == ["A#0", "A#1", "B#0", "B#1"]
    assert [c.chunk_id for c in limit_per_article(chunks, 1)] == ["A#0", "B#0"]
    assert len(limit_per_article(chunks, None)) == 5


def test_gate_uses_similarity_without_reranker() -> None:
    params = RetrievalParams(min_similarity=0.5)
    low = [chunk("A#0", "A", similarity=0.4), chunk("B#0", "B", similarity=0.45)]
    high = [chunk("A#0", "A", similarity=0.4), chunk("B#0", "B", similarity=0.55)]
    assert not is_relevant(low, params, reranked=False)
    assert is_relevant(high, params, reranked=False)
    assert not is_relevant([], params, reranked=False)


def test_gate_uses_rerank_score_when_reranked() -> None:
    params = RetrievalParams(min_similarity=0.99, min_rerank_score=-5.0)
    good = [chunk("A#0", "A", score=-3.0, similarity=0.1)]
    bad = [chunk("A#0", "A", score=-7.0, similarity=0.9)]
    assert is_relevant(good, params, reranked=True)
    assert not is_relevant(bad, params, reranked=True)
    # Without a reranker the logit threshold must not apply to fused scores.
    assert not is_relevant(good, params, reranked=False)


def test_hash_embedder_gets_a_permissive_gate() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert build_params(settings, HashEmbedder()).min_similarity < RetrievalParams().min_similarity


# --- reranker --------------------------------------------------------------------------------


class FakeCrossEncoder:
    """Scores a document by how many query words it contains."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, list[str]]] = []

    def rerank(self, query: str, documents: Iterable[str], **kwargs: Any) -> Iterable[float]:
        docs = list(documents)
        self.seen.append((query, docs))
        words = set(query.lower().split())
        return [float(len(words & set(d.lower().split()))) for d in docs]


async def test_reranker_orders_by_cross_encoder_score_and_replaces_score() -> None:
    fake = FakeCrossEncoder()
    reranker = FastEmbedReranker(cross_encoder=fake)
    chunks = [
        chunk("A#0", "A", score=0.9),
        chunk("B#0", "B", score=0.5).model_copy(update={"text": "return window days"}),
        chunk("C#0", "C", score=0.1).model_copy(update={"text": "return"}),
    ]
    out = await reranker.rerank("return window days", chunks, top_k=2)
    assert [c.chunk_id for c in out] == ["B#0", "C#0"]
    assert [c.score for c in out] == [3.0, 1.0]
    # The cross-encoder reads title and heading too.
    assert fake.seen[0][1][0] == rerank_document(chunks[0])
    assert "Title A" in fake.seen[0][1][0] and "Heading" in fake.seen[0][1][0]


async def test_reranker_handles_no_candidates() -> None:
    assert await FastEmbedReranker(cross_encoder=FakeCrossEncoder()).rerank("q", [], top_k=3) == []


def test_factory_builds_no_reranker_by_default() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.reranker == "none"
    assert build_reranker(settings) is None


def test_factory_wires_fastembed_reranker_without_downloading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created: list[tuple[str, str | None]] = []

    class StubTextCrossEncoder:
        def __init__(self, model_name: str, cache_dir: str | None = None) -> None:
            created.append((model_name, cache_dir))

        def rerank(self, query: str, documents: Iterable[str], **kwargs: Any) -> list[float]:
            return [1.0 for _ in documents]

    module = types.ModuleType("fastembed.rerank.cross_encoder")
    module.TextCrossEncoder = StubTextCrossEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed.rerank.cross_encoder", module)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        reranker="fastembed",
        reranker_model="Xenova/test-model",
        fastembed_cache_dir=tmp_path,
    )
    reranker = build_reranker(settings)
    assert isinstance(reranker, FastEmbedReranker)
    assert created == [("Xenova/test-model", str(tmp_path))]


# --- evaluate_retrieval math -------------------------------------------------------------------


class ScriptedRetriever:
    """Returns canned article-id lists (one chunk per entry) and a canned relevant flag."""

    def __init__(self, results: dict[str, tuple[list[str], bool]]) -> None:
        self._results = results

    async def search(self, query: str, k: int = 5) -> SearchResponse:
        ids, relevant = self._results[query]
        chunks = [chunk(f"{a}#{i}", a) for i, a in enumerate(ids)]
        return SearchResponse(query=query, chunks=chunks, relevant=relevant)


async def test_evaluate_retrieval_computes_recall_mrr_and_no_answer_accuracy() -> None:
    retriever = ScriptedRetriever(
        {
            "q1": (["KB-001", "KB-002"], True),  # relevant at rank 1
            "q2": (["KB-009", "KB-003", "KB-004"], True),  # relevant at rank 2
            "q3": (["KB-005", "KB-006"], True),  # miss
            "q4": (["KB-001"], False),  # unanswerable, correctly not relevant
            "q5": (["KB-001"], True),  # unanswerable, wrongly relevant
            "q6": (["KB-007", "KB-007", "KB-008", "KB-001"], True),  # dedupe: KB-001 is rank 3
        }
    )
    queries = [
        LabeledQuery(id="1", query="q1", relevant=["KB-001"]),
        LabeledQuery(id="2", query="q2", relevant=["KB-003", "KB-004"]),
        LabeledQuery(id="3", query="q3", relevant=["KB-001"]),
        LabeledQuery(id="4", query="q4", relevant=[]),
        LabeledQuery(id="5", query="q5", relevant=[]),
        LabeledQuery(id="6", query="q6", relevant=["KB-001"]),
    ]
    m = await evaluate_retrieval(retriever, queries, k=5)
    assert (m.answerable, m.unanswerable) == (4, 2)
    assert m.recall_at_k == pytest.approx(3 / 4)
    assert m.mrr == pytest.approx((1 + 1 / 2 + 0 + 1 / 3) / 4)
    assert m.no_answer_accuracy == pytest.approx(0.5)
    assert m.per_query[5].retrieved_articles == ["KB-007", "KB-008", "KB-001"]
    assert m.per_query[3].hit_at_k is None and m.per_query[3].reciprocal_rank is None


async def test_evaluate_retrieval_k_limits_distinct_articles() -> None:
    retriever = ScriptedRetriever({"q": (["KB-001", "KB-002", "KB-003"], True)})
    q = [LabeledQuery(id="1", query="q", relevant=["KB-003"])]
    assert (await evaluate_retrieval(retriever, q, k=2)).recall_at_k == 0.0
    assert (await evaluate_retrieval(retriever, q, k=3)).recall_at_k == 1.0


async def test_evaluate_retrieval_without_unanswerable_reports_none() -> None:
    retriever = ScriptedRetriever({"q": (["KB-001"], True)})
    m = await evaluate_retrieval(retriever, [LabeledQuery(id="1", query="q", relevant=["KB-001"])])
    assert m.no_answer_accuracy is None


# --- the labeled dataset ---


def test_labeled_queries_are_valid_and_cover_the_help_center() -> None:
    queries = load_queries(QUERIES)
    assert len(queries) >= 60
    assert len({q.id for q in queries}) == len(queries)
    assert sum(not q.relevant for q in queries) >= 8
    categories = {a.category for a in load_articles(HELP_CENTER)}
    assert categories == {q.category for q in queries if q.category}
    article_ids = {a.id for a in load_articles(HELP_CENTER)}
    import yaml

    labels = yaml.safe_load(LABELS.read_text(encoding="utf-8"))["articles"]
    stale = {a["id"] for a in labels if "outdated" in a["flags"]}
    for q in queries:
        assert set(q.relevant) <= article_ids, q.id
        assert not set(q.relevant) & stale, f"{q.id} labels an outdated article as relevant"
        assert len(q.relevant) == len(set(q.relevant)), q.id
