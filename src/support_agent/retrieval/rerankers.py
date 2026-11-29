"""Cross-encoder reranking behind the `Reranker` interface."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol

from support_agent.contracts.retrieval import RetrievedChunk


class CrossEncoder(Protocol):
    """The slice of fastembed's TextCrossEncoder we use: one raw score per document."""

    def rerank(self, query: str, documents: Iterable[str], **kwargs: Any) -> Iterable[float]: ...


def rerank_document(chunk: RetrievedChunk) -> str:
    """What the cross-encoder reads: title and heading give the section its context."""
    return "\n".join(part for part in (chunk.title, chunk.heading, chunk.text) if part)


class FastEmbedReranker:
    """fastembed cross-encoder (ONNX, CPU). Scores are raw logits: higher is better, unbounded.

    Pass `cross_encoder` to inject a fake in tests so nothing is downloaded."""

    def __init__(
        self,
        model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2",
        cache_dir: Path | None = None,
        *,
        cross_encoder: CrossEncoder | None = None,
    ) -> None:
        self.model_name = model_name
        if cross_encoder is not None:
            self._model: CrossEncoder = cross_encoder
        else:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            self._model = TextCrossEncoder(
                model_name=model_name, cache_dir=str(cache_dir) if cache_dir else None
            )

    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        items = list(chunks)
        if not items:
            return []
        docs = [rerank_document(c) for c in items]
        scores = await asyncio.to_thread(
            lambda: [float(s) for s in self._model.rerank(query, docs)]
        )
        order = sorted(range(len(items)), key=lambda i: scores[i], reverse=True)
        return [items[i].model_copy(update={"score": scores[i]}) for i in order[:top_k]]
