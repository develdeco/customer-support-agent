"""Retrieval metrics on labeled queries: recall@k and MRR at article level."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import yaml

from support_agent.contracts.retrieval import (
    LabeledQuery,
    QueryResult,
    RetrievalMetrics,
    Retriever,
)


def load_queries(path: Path) -> list[LabeledQuery]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [LabeledQuery.model_validate(q) for q in raw["queries"]]


async def evaluate_retrieval(
    retriever: Retriever, queries: Sequence[LabeledQuery], k: int = 5
) -> RetrievalMetrics:
    results: list[QueryResult] = []
    for q in queries:
        response = await retriever.search(q.query, k=k)
        articles = list(dict.fromkeys(c.article_id for c in response.chunks))[:k]
        if q.relevant:
            ranks = [i for i, a in enumerate(articles, start=1) if a in q.relevant]
            hit, rr = bool(ranks), (1.0 / ranks[0] if ranks else 0.0)
        else:
            hit, rr = None, None
        results.append(
            QueryResult(
                id=q.id,
                query=q.query,
                retrieved_articles=articles,
                relevant=q.relevant,
                reported_relevant=response.relevant,
                hit_at_k=hit,
                reciprocal_rank=rr,
            )
        )
    answerable = [r for r in results if r.relevant]
    unanswerable = [r for r in results if not r.relevant]
    return RetrievalMetrics(
        k=k,
        answerable=len(answerable),
        unanswerable=len(unanswerable),
        recall_at_k=sum(bool(r.hit_at_k) for r in answerable) / len(answerable)
        if answerable
        else 0.0,
        mrr=sum(r.reciprocal_rank or 0.0 for r in answerable) / len(answerable)
        if answerable
        else 0.0,
        no_answer_accuracy=(
            sum(not r.reported_relevant for r in unanswerable) / len(unanswerable)
            if unanswerable
            else None
        ),
        per_query=results,
    )
