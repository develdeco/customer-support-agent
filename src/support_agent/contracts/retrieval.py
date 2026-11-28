"""Help-center retrieval: articles, chunks, and the search interface the tool calls."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Protocol

from pydantic import BaseModel, Field


class Article(BaseModel):
    id: str = Field(pattern=r"^KB-\d{3}$")
    slug: str
    title: str
    category: str
    updated_at: date
    body: str = Field(description="Markdown body without front matter")


class Chunk(BaseModel):
    id: str = Field(description="'{article_id}#{index}'")
    article_id: str
    index: int
    heading: str | None = None
    text: str


class RetrievedChunk(BaseModel):
    chunk_id: str
    article_id: str
    title: str
    slug: str
    category: str
    updated_at: date
    heading: str | None = None
    text: str
    rank: int = Field(ge=1, description="1-based rank after fusion and reranking")
    score: float = Field(description="Final fused or reranked score (higher is better)")
    fts_rank: int | None = Field(default=None, description="Rank in the full-text list, if any")
    vector_rank: int | None = Field(default=None, description="Rank in the vector list, if any")
    similarity: float | None = Field(default=None, description="Cosine similarity to the query")


class SearchResponse(BaseModel):
    query: str
    chunks: list[RetrievedChunk]
    relevant: bool = Field(
        description=(
            "False when nothing retrieved is plausibly relevant; the agent must then say it "
            "does not know and offer a handoff instead of guessing."
        )
    )


class Embedder(Protocol):
    model_name: str
    dim: int

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]: ...


class Retriever(Protocol):
    async def search(self, query: str, k: int = 5) -> SearchResponse: ...


# --- retrieval evaluation (shared by the retrieval module and evals/) --------------


class LabeledQuery(BaseModel):
    """One row of evals/datasets/v1/retrieval_queries.yaml."""

    id: str
    query: str
    relevant: list[str] = Field(
        description="Relevant article ids, best first; empty means the help center has no answer"
    )
    category: str | None = None


class QueryResult(BaseModel):
    id: str
    query: str
    retrieved_articles: list[str] = Field(description="Distinct article ids in rank order")
    relevant: list[str]
    reported_relevant: bool = Field(description="SearchResponse.relevant")
    hit_at_k: bool | None = Field(description="None for unanswerable queries")
    reciprocal_rank: float | None = Field(description="None for unanswerable queries")


class RetrievalMetrics(BaseModel):
    k: int
    answerable: int
    unanswerable: int
    recall_at_k: float = Field(
        description="Share of answerable queries with a relevant article "
        "in the top k distinct articles"
    )
    mrr: float = Field(
        description="Mean reciprocal rank of the first relevant article "
        "(0 when absent from the top k)"
    )
    no_answer_accuracy: float | None = Field(
        description="Share of unanswerable queries reported as not relevant"
    )
    per_query: list[QueryResult]
