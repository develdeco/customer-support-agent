"""Write articles and their embedded chunks to Postgres."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.contracts.retrieval import Article, Embedder
from support_agent.db.models import ArticleRow, ChunkRow
from support_agent.db.schema import KB_TABLES, truncate
from support_agent.retrieval.articles import DEFAULT_MIN_CHARS, chunk_article


def embedding_text(title: str, heading: str | None, text: str) -> str:
    """What we embed for a chunk: title and heading give the section its context."""
    return "\n".join(part for part in (title, heading, text) if part)


async def index_articles(
    engine: AsyncEngine,
    articles: Sequence[Article],
    embedder: Embedder,
    *,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> int:
    """Replace the help-center index. Returns the number of chunks written."""
    rows: list[dict[str, object]] = []
    for article in articles:
        for chunk in chunk_article(article, min_chars=min_chars):
            rows.append(
                {
                    "id": chunk.id,
                    "article_id": article.id,
                    "chunk_index": chunk.index,
                    "heading": chunk.heading,
                    "title": article.title,
                    "content": chunk.text,
                }
            )
    vectors = await embedder.embed_documents(
        [embedding_text(str(r["title"]), r["heading"], str(r["content"])) for r in rows]  # type: ignore[arg-type]
    )
    for row, vec in zip(rows, vectors, strict=True):
        row["embedding"] = vec

    await truncate(engine, KB_TABLES)
    async with engine.begin() as conn:
        await conn.execute(insert(ArticleRow), [a.model_dump() for a in articles])
        if rows:
            await conn.execute(insert(ChunkRow), rows)
    return len(rows)
