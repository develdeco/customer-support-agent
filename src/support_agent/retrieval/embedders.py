"""Embedders: local fastembed for real use, a deterministic hashing embedder for offline tests."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_TOKEN = re.compile(r"[a-z0-9]+")


class HashEmbedder:
    """Bag-of-words feature hashing into `dim` buckets, L2-normalized. No model, no network.

    Lexical overlap gives positive cosine similarity, which is enough for offline tests."""

    MODEL_PREFIX = "hash-"

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim
        self.model_name = f"{self.MODEL_PREFIX}{dim}"

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in _TOKEN.findall(text.lower()):
            h = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class FastEmbedEmbedder:
    """fastembed TextEmbedding (ONNX, CPU). The model downloads once into the cache dir."""

    def __init__(self, model_name: str, dim: int, cache_dir: Path | None = None) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self.dim = dim
        self._model: Any = TextEmbedding(
            model_name=model_name, cache_dir=str(cache_dir) if cache_dir else None
        )

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        items = list(texts)
        return await asyncio.to_thread(
            lambda: [v.tolist() for v in self._model.passage_embed(items)]
        )

    async def embed_query(self, text: str) -> list[float]:
        return await asyncio.to_thread(lambda: next(iter(self._model.query_embed(text))).tolist())
