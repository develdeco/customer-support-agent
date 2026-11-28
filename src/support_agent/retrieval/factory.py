"""Builds the retrieval stack from Settings. Owned by the retrieval module."""

from __future__ import annotations

from support_agent.config import Settings
from support_agent.contracts.retrieval import Embedder, Reranker
from support_agent.db.engine import SessionFactory
from support_agent.retrieval.embedders import FastEmbedEmbedder, HashEmbedder
from support_agent.retrieval.hybrid import HybridRetriever


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedder == "hash":
        return HashEmbedder(settings.embedding_dim)
    return FastEmbedEmbedder(
        settings.embedding_model, settings.embedding_dim, settings.fastembed_cache_dir
    )


def build_reranker(settings: Settings) -> Reranker | None:
    return None


def build_retriever(
    sessions: SessionFactory, settings: Settings, embedder: Embedder
) -> HybridRetriever:
    return HybridRetriever(sessions, embedder, build_reranker(settings))
