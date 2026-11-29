"""Composition root: builds every service from Settings. Used by the API, CLI, evals and tests."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.agent.models import AnthropicChatModel
from support_agent.agent.runner import RunnerDeps, TurnRunner
from support_agent.commerce.service import PostgresCommerceService
from support_agent.config import Settings
from support_agent.contracts.model import ChatModel
from support_agent.contracts.retrieval import Embedder
from support_agent.contracts.tools import TurnGuard
from support_agent.contracts.tracing import Tracer
from support_agent.conversations.store import PostgresConversationStore, StoreEscalator
from support_agent.db.engine import SessionFactory, make_engine, make_session_factory
from support_agent.guardrails.factory import build_guard
from support_agent.observability.tracing import build_tracer
from support_agent.pricing import load_pricing
from support_agent.retrieval.factory import build_embedder, build_retriever
from support_agent.retrieval.hybrid import HybridRetriever
from support_agent.tools.factory import build_tool_executor


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine
    sessions: SessionFactory
    embedder: Embedder
    retriever: HybridRetriever
    commerce: PostgresCommerceService
    store: PostgresConversationStore
    tracer: Tracer
    runner: TurnRunner

    async def aclose(self) -> None:
        self.tracer.flush()
        shutdown = getattr(self.tracer, "shutdown", None)
        if shutdown is not None:
            await asyncio.to_thread(shutdown)
        await self.engine.dispose()


def build_model(settings: Settings) -> ChatModel:
    if settings.llm_provider == "demo":
        from support_agent.agent.demo import demo_model

        return demo_model(settings.refund_auto_approve_limit)
    if settings.llm_provider == "fake":
        raise RuntimeError("LLM_PROVIDER=fake needs an explicit model passed to build_container")
    settings.require_models()
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else ""
    if not key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set (see .env.example). To only click through the product "
            "without a key, set LLM_PROVIDER=demo (a rule-based stand-in; not for evals)"
        )
    return AnthropicChatModel(api_key=key, timeout_seconds=settings.llm_timeout_seconds)


def build_container(
    settings: Settings,
    *,
    model: ChatModel | None = None,
    embedder: Embedder | None = None,
    tracer: Tracer | None = None,
    engine: AsyncEngine | None = None,
    guard: TurnGuard | None = None,
) -> Container:
    engine = engine or make_engine(settings.database_url)
    sessions = make_session_factory(engine)
    embedder = embedder or build_embedder(settings)
    retriever = build_retriever(sessions, settings, embedder)
    commerce = PostgresCommerceService(sessions)
    store = PostgresConversationStore(sessions)
    tracer = tracer or build_tracer(settings)
    runner = TurnRunner(
        RunnerDeps(
            settings=settings,
            store=store,
            commerce=commerce,
            retriever=retriever,
            escalator=StoreEscalator(store),
            tools=build_tool_executor(settings),
            guard=guard or build_guard(settings),
            model=model or build_model(settings),
            tracer=tracer,
            pricing=load_pricing(settings.pricing_file),
        )
    )
    return Container(
        settings=settings,
        engine=engine,
        sessions=sessions,
        embedder=embedder,
        retriever=retriever,
        commerce=commerce,
        store=store,
        tracer=tracer,
        runner=runner,
    )
