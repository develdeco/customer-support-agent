"""Builds the retrieval stack from Settings. Owned by the retrieval module."""

from __future__ import annotations

from support_agent.config import Settings
from support_agent.contracts.retrieval import Embedder, Reranker
from support_agent.db.engine import SessionFactory
from support_agent.retrieval.embedders import FastEmbedEmbedder, HashEmbedder
from support_agent.retrieval.hybrid import HybridRetriever, RetrievalParams
from support_agent.retrieval.rerankers import FastEmbedReranker


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedder == "hash":
        return HashEmbedder(settings.embedding_dim)
    return FastEmbedEmbedder(
        settings.embedding_model, settings.embedding_dim, settings.fastembed_cache_dir
    )


def build_reranker(settings: Settings) -> Reranker | None:
    if settings.reranker == "fastembed":
        return FastEmbedReranker(settings.reranker_model, settings.fastembed_cache_dir)
    return None


# HashEmbedder cosines are lexical-overlap values on a different scale from bge-small, so the
# calibrated thresholds do not apply; this permissive gate keeps offline tests meaningful.
HASH_EMBEDDER_MIN_SIMILARITY = 0.1


def build_params(settings: Settings, embedder: Embedder) -> RetrievalParams:
    # Keyed on the model name, not the class, so wrappers (e.g. the eval harness's cache) that
    # forward `model_name` get the right gate.
    if embedder.model_name.startswith(HashEmbedder.MODEL_PREFIX):
        return RetrievalParams(min_similarity=HASH_EMBEDDER_MIN_SIMILARITY)
    return RetrievalParams()


def build_retriever(
    sessions: SessionFactory, settings: Settings, embedder: Embedder
) -> HybridRetriever:
    return HybridRetriever(
        sessions, embedder, build_reranker(settings), params=build_params(settings, embedder)
    )
