"""Hybrid retrieval: Postgres full-text + pgvector cosine, fused with reciprocal rank fusion."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import bindparam, func, select

from support_agent.contracts.retrieval import Embedder, Reranker, RetrievedChunk, SearchResponse
from support_agent.db.engine import SessionFactory
from support_agent.db.models import ArticleRow, ChunkRow

RRF_K = 60


def rrf(*ranked: Sequence[str], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion over id lists ordered best-first."""
    scores: dict[str, float] = {}
    for ids in ranked:
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return scores


class NoopReranker:
    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        return list(chunks)[:top_k]


class HybridRetriever:
    def __init__(
        self,
        sessions: SessionFactory,
        embedder: Embedder,
        reranker: Reranker | None = None,
        *,
        candidates: int = 20,
        min_similarity: float = 0.35,
    ) -> None:
        self._sessions = sessions
        self._embedder = embedder
        self._reranker = reranker or NoopReranker()
        self._candidates = candidates
        self._min_similarity = min_similarity

    async def search(self, query: str, k: int = 5) -> SearchResponse:
        qvec = await self._embedder.embed_query(query)
        tsq = func.websearch_to_tsquery("english", bindparam("q"))
        async with self._sessions() as session:
            fts_rows = (
                (
                    await session.execute(
                        select(ChunkRow.id)
                        .where(ChunkRow.search_tsv.op("@@")(tsq))
                        .order_by(func.ts_rank_cd(ChunkRow.search_tsv, tsq).desc())
                        .limit(self._candidates),
                        {"q": query},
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
                    .limit(self._candidates)
                )
            ).all()
            fts_ids = list(fts_rows)
            vec_ids = [r.id for r in vec_rows]
            similarity = {r.id: 1.0 - float(r.distance) for r in vec_rows}
            fused = rrf(fts_ids, vec_ids)
            top_ids = sorted(fused, key=lambda i: fused[i], reverse=True)[: self._candidates]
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
        ranked = await self._reranker.rerank(query, candidates, top_k=k)
        chunks = [c.model_copy(update={"rank": i}) for i, c in enumerate(ranked[:k], start=1)]
        relevant = any(
            (c.similarity or 0.0) >= self._min_similarity or c.fts_rank is not None for c in chunks
        )
        return SearchResponse(query=query, chunks=chunks, relevant=relevant)
