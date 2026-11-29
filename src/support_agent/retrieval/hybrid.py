"""Hybrid retrieval: Postgres full-text + pgvector cosine, fused with reciprocal rank fusion,
optionally reranked by a cross-encoder, with per-article diversity and a calibrated gate."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import bindparam, func, select

from support_agent.contracts.retrieval import Embedder, Reranker, RetrievedChunk, SearchResponse
from support_agent.db.engine import SessionFactory
from support_agent.db.models import ArticleRow, ChunkRow

RRF_K = 60
_WORD = re.compile(r"[A-Za-z0-9]+")


def rrf(*ranked: Sequence[str], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion over id lists ordered best-first."""
    scores: dict[str, float] = {}
    for ids in ranked:
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return scores


@dataclass(frozen=True)
class RetrievalParams:
    """Tunable retrieval knobs. Defaults come from the measured sweeps in ADR 0020."""

    candidates: int = 10
    rrf_k: int = RRF_K
    max_per_article: int | None = 2
    fts_any_word: bool = False
    # Gate: `relevant` is true when the best returned chunk clears a threshold. With a reranker
    # (and `min_rerank_score` set) the cross-encoder logit decides; otherwise the best cosine
    # similarity does.
    # Thresholds are calibrated on evals/datasets/v1/retrieval_queries.yaml (ADR 0020): cosine
    # for BAAI/bge-small-en-v1.5, logit for Xenova/ms-marco-MiniLM-L-6-v2. Recalibrate on a
    # model change.
    min_similarity: float = 0.65
    min_rerank_score: float | None = -8.6


def fts_query_text(query: str, any_word: bool) -> str:
    """Text handed to websearch_to_tsquery. Plain websearch ANDs every word, so a chatty
    question with one off-vocabulary word matches nothing; 'or' joins make any word match
    (ts_rank_cd still prefers chunks that match more of them)."""
    if not any_word:
        return query
    words = _WORD.findall(query)
    return " or ".join(words) if words else query


def limit_per_article(
    chunks: Sequence[RetrievedChunk], max_per_article: int | None
) -> list[RetrievedChunk]:
    """Keep input order but drop chunks beyond `max_per_article` from the same article."""
    if max_per_article is None:
        return list(chunks)
    seen: dict[str, int] = {}
    kept: list[RetrievedChunk] = []
    for chunk in chunks:
        count = seen.get(chunk.article_id, 0)
        if count < max_per_article:
            kept.append(chunk)
            seen[chunk.article_id] = count + 1
    return kept


def is_relevant(
    chunks: Sequence[RetrievedChunk], params: RetrievalParams, *, reranked: bool
) -> bool:
    """Gate on real scores. False tells the agent to say it does not know and offer a human."""
    if not chunks:
        return False
    if reranked and params.min_rerank_score is not None:
        return max(c.score for c in chunks) >= params.min_rerank_score
    return max((c.similarity or 0.0) for c in chunks) >= params.min_similarity


class HybridRetriever:
    def __init__(
        self,
        sessions: SessionFactory,
        embedder: Embedder,
        reranker: Reranker | None = None,
        *,
        params: RetrievalParams | None = None,
    ) -> None:
        self._sessions = sessions
        self._embedder = embedder
        self._reranker = reranker
        self.params = params or RetrievalParams()

    async def search(self, query: str, k: int = 5) -> SearchResponse:
        p = self.params
        qvec = await self._embedder.embed_query(query)
        tsq = func.websearch_to_tsquery("english", bindparam("q"))
        async with self._sessions() as session:
            fts_rows = (
                (
                    await session.execute(
                        select(ChunkRow.id)
                        .where(ChunkRow.search_tsv.op("@@")(tsq))
                        .order_by(func.ts_rank_cd(ChunkRow.search_tsv, tsq).desc())
                        .limit(p.candidates),
                        {"q": fts_query_text(query, p.fts_any_word)},
                    )
                )
                .scalars()
                .all()
            )
            distance = ChunkRow.embedding.cosine_distance(qvec)
            vec_rows = (
                await session.execute(
                    select(ChunkRow.id, distance.label("distance"))
                    .order_by(distance)
                    .limit(p.candidates)
                )
            ).all()
            fts_ids = list(fts_rows)
            vec_ids = [r.id for r in vec_rows]
            similarity = {r.id: 1.0 - float(r.distance) for r in vec_rows}
            fused = rrf(fts_ids, vec_ids, k=p.rrf_k)
            top_ids = sorted(fused, key=lambda i: fused[i], reverse=True)[: p.candidates]
            if not top_ids:
                return SearchResponse(query=query, chunks=[], relevant=False)
            rows = (
                await session.execute(
                    select(ChunkRow, ArticleRow)
                    .join(ArticleRow, ArticleRow.id == ChunkRow.article_id)
                    .where(ChunkRow.id.in_(top_ids))
                )
            ).all()
            # Similarity for FTS-only hits, so every candidate has a comparable relevance signal.
            missing = [i for i in top_ids if i not in similarity]
            if missing:
                extra = (
                    await session.execute(
                        select(ChunkRow.id, distance.label("distance")).where(
                            ChunkRow.id.in_(missing)
                        )
                    )
                ).all()
                similarity.update({r.id: 1.0 - float(r.distance) for r in extra})

        by_id = {chunk.id: (chunk, article) for chunk, article in rows}
        fts_rank = {cid: i for i, cid in enumerate(fts_ids, start=1)}
        vec_rank = {cid: i for i, cid in enumerate(vec_ids, start=1)}
        candidates = [
            RetrievedChunk(
                chunk_id=cid,
                article_id=by_id[cid][1].id,
                title=by_id[cid][1].title,
                slug=by_id[cid][1].slug,
                category=by_id[cid][1].category,
                updated_at=by_id[cid][1].updated_at,
                heading=by_id[cid][0].heading,
                text=by_id[cid][0].content,
                rank=pos,
                score=fused[cid],
                fts_rank=fts_rank.get(cid),
                vector_rank=vec_rank.get(cid),
                similarity=similarity.get(cid),
            )
            for pos, cid in enumerate(top_ids, start=1)
            if cid in by_id
        ]
        # Rerank every candidate (cheap at this scale), then enforce diversity, then cut to k.
        ranked = (
            await self._reranker.rerank(query, candidates, top_k=len(candidates))
            if self._reranker is not None
            else candidates
        )
        diverse = limit_per_article(ranked, p.max_per_article)[:k]
        chunks = [c.model_copy(update={"rank": i}) for i, c in enumerate(diverse, start=1)]
        relevant = is_relevant(chunks, p, reranked=self._reranker is not None)
        return SearchResponse(query=query, chunks=chunks, relevant=relevant)
