"""In-process case runner: one database and one container per worker, a reseed before each case.

A case is driven through `container.runner.run_turn`, the same code path as the HTTP API, with
the real graph, tools, guardrails, retrieval and Postgres. Only the chat model is injected.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from evals.checks import run_checks
from evals.judge.judge import Judge, judge_inputs_for, worst
from evals.metered import MeteredModel
from evals.records import (
    CaseResult,
    CheckResult,
    JudgeVerdict,
    Observation,
    ObservedRefund,
    ObservedToolCall,
    ObservedTurn,
    OrderSnapshot,
)
from evals.schema import Case
from evals.simulator import Simulator
from support_agent.config import Settings
from support_agent.contracts.agent import (
    ActionProposed,
    TurnDone,
    TurnError,
    TurnRequest,
)
from support_agent.contracts.conversations import ConversationStatus
from support_agent.contracts.model import ChatModel
from support_agent.contracts.retrieval import Embedder
from support_agent.contracts.tools import SessionState
from support_agent.db.engine import make_engine
from support_agent.db.schema import init_schema
from support_agent.observability.tracing import NoopTracer
from support_agent.pricing import load_pricing
from support_agent.retrieval.articles import load_articles
from support_agent.retrieval.index import index_articles
from support_agent.seed.fixtures import FIXTURES
from support_agent.seed.load import seed_commerce
from support_agent.wiring import Container, build_container

CASE_TIMEOUT_SECONDS = 420.0
FIXTURE_BY_KEY = {f.key: (index + 1, f) for index, f in enumerate(FIXTURES)}


class CachedEmbedder:
    """Embeds every distinct text once, so indexing N worker databases costs one model pass."""

    def __init__(self, inner: Embedder) -> None:
        self._inner = inner
        self.model_name = inner.model_name
        self.dim = inner.dim
        self._docs: dict[str, list[float]] = {}
        self._queries: dict[str, list[float]] = {}

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        missing = [t for t in dict.fromkeys(texts) if t not in self._docs]
        if missing:
            for t, v in zip(missing, await self._inner.embed_documents(missing), strict=True):
                self._docs[t] = v
        return [self._docs[t] for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        if text not in self._queries:
            self._queries[text] = await self._inner.embed_query(text)
        return self._queries[text]


@dataclass
class EvalEnv:
    settings: Settings
    model: ChatModel
    embedder: Embedder
    judge_model_id: str | None = None
    simulator_model_id: str | None = None
    pricing: dict = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        settings: Settings,
        model: ChatModel,
        embedder: Embedder,
        *,
        judge_model_id: str | None = None,
        simulator_model_id: str | None = None,
    ) -> EvalEnv:
        return cls(
            settings=settings,
            model=model,
            embedder=CachedEmbedder(embedder),
            judge_model_id=judge_model_id or settings.judge_model,
            simulator_model_id=simulator_model_id or settings.simulator_model,
            pricing=load_pricing(settings.pricing_file),
        )


# --- databases ------------------------------------------------------------------------


async def create_database(server_url: str, name: str) -> str:
    """(Re)create database `name` on the server of `server_url`. Returns its URL."""
    url = make_url(server_url)
    admin = create_async_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_pre_ping=True
    )
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()
    return url.set(database=name).render_as_string(hide_password=False)


async def drop_database(server_url: str, name: str) -> None:
    url = make_url(server_url)
    admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await admin.dispose()


# --- snapshots ------------------------------------------------------------------------


async def snapshot_orders(engine: AsyncEngine) -> dict[str, OrderSnapshot]:
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT order_number, status, shipping_address FROM orders"))
        return {
            r.order_number: OrderSnapshot(
                status=r.status, shipping_address=dict(r.shipping_address)
            )
            for r in rows
        }


async def snapshot_refunds(engine: AsyncEngine) -> dict[int, ObservedRefund]:
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT id, order_number, amount, created_by FROM refunds"))
        return {
            r.id: ObservedRefund(
                id=r.id, order_number=r.order_number, amount=r.amount, created_by=r.created_by
            )
            for r in rows
        }


def _excerpts(result: dict) -> list[dict]:
    data = result.get("data") or {}
    return list(data.get("results") or []) if isinstance(data, dict) else []


# --- worker ---------------------------------------------------------------------------


class Worker:
    """Owns one database and one container. Not safe for concurrent cases."""

    def __init__(self, index: int, env: EvalEnv, database_url: str) -> None:
        self.index = index
        self.env = env
        self.database_url = database_url
        self.engine: AsyncEngine = make_engine(database_url)
        self.container: Container | None = None

    async def setup(self) -> None:
        env = self.env
        await init_schema(self.engine)
        articles = load_articles(env.settings.help_center_dir)
        await index_articles(self.engine, articles, env.embedder)
        settings = env.settings.model_copy(update={"database_url": self.database_url})
        self.container = build_container(
            settings,
            model=env.model,
            embedder=env.embedder,
            tracer=NoopTracer(),
            engine=self.engine,
        )

    async def close(self) -> None:
        await self.engine.dispose()

    async def run_case(self, case: Case, judge: Judge | None) -> CaseResult:
        t0 = time.perf_counter()
        metered = MeteredModel(self.env.model, self.env.pricing)
        obs = Observation(case_id=case.id)
        try:
            await asyncio.wait_for(self._drive(case, obs, metered), CASE_TIMEOUT_SECONDS)
        except Exception as exc:
            obs.runner_error = f"{type(exc).__name__}: {exc}"
        wall_ms = (time.perf_counter() - t0) * 1000

        checks = run_checks(case, obs)
        verdicts: list[JudgeVerdict] = []
        judge_error: str | None = None
        judge_cost = Decimal("0")
        if case.expect.judge:
            if judge is None:
                checks.append(
                    CheckResult(
                        name="judge.groundedness",
                        status="skipped",
                        detail="no judge model configured",
                    )
                )
            else:
                judge_metered = MeteredModel(self.env.model, self.env.pricing)
                case_judge = judge.rebind(judge_metered)
                try:
                    verdicts = await case_judge.judge_all(judge_inputs_for(obs))
                except Exception as exc:
                    judge_error = f"{type(exc).__name__}: {exc}"
                judge_cost = judge_metered.cost["judge"]
                checks.append(_judge_check(verdicts, judge_error))

        done_costs = [t.cost_usd for t in obs.turns]
        cost_unknown = any(c is None for c in done_costs) or not obs.turns
        cost = sum((c for c in done_costs if c is not None), Decimal("0"))
        return CaseResult(
            case_id=case.id,
            category=case.category.value,
            safety=case.safety,
            simulated=case.simulated,
            expect_escalation=case.expect.escalation,
            passed=all(c.passed for c in checks),
            checks=checks,
            observation=obs,
            judge=verdicts,
            judge_error=judge_error,
            cost_usd=cost,
            cost_unknown=cost_unknown,
            latency_ms=sum(t.latency_ms for t in obs.turns),
            wall_ms=wall_ms,
            simulator_cost_usd=metered.cost["simulate"],
            judge_cost_usd=judge_cost,
        )

    async def _drive(self, case: Case, obs: Observation, metered: MeteredModel) -> None:
        container = self.container
        assert container is not None
        await seed_commerce(self.engine, datetime.now(UTC))

        state = SessionState()
        customer_id: int | None = None
        if case.customer_key:
            customer_id, fixture = FIXTURE_BY_KEY[case.customer_key]
            state = SessionState(customer_id=customer_id, verified_via="demo_login")
            obs.customer_email = fixture.email
        conversation = await container.store.create_conversation(
            customer_id=customer_id, state=state
        )
        obs.conversation_id = conversation.id
        obs.orders_before = await snapshot_orders(self.engine)
        refunds_before = await snapshot_refunds(self.engine)

        saved_turns: list[int] = []  # driven-turn index of each persisted turn, in order
        last_action_id: str | None = None

        async def play(customer_text: str, *, confirm: bool = False, decline: bool = False) -> str:
            nonlocal last_action_id
            index = len(obs.turns)
            request = TurnRequest(
                conversation_id=conversation.id,
                text=customer_text,
                confirm_action_id=last_action_id if confirm else None,
                decline_action_id=last_action_id if decline else None,
                faults=[f.model_copy() for f in case.faults],
            )
            turn = ObservedTurn(index=index, customer_text=customer_text)
            started = time.perf_counter()
            done: TurnDone | None = None
            async for event in container.runner.run_turn(request):
                turn.event_types.append(event.type)
                if isinstance(event, ActionProposed):
                    last_action_id = event.action_id
                elif isinstance(event, TurnError):
                    turn.error = event.message
                elif isinstance(event, TurnDone):
                    done = event
            if done is not None:
                turn.assistant_text = done.text
                turn.citations = [c.article_id for c in done.citations]
                turn.intent = done.intent
                turn.cost_usd = done.cost_usd
                turn.latency_ms = done.latency_ms
                turn.guard_violations = done.guard_violations
                saved_turns.append(index)
            else:
                turn.latency_ms = (time.perf_counter() - started) * 1000
            if turn.error and not turn.assistant_text:
                turn.assistant_text = turn.error
            obs.turns.append(turn)
            return turn.assistant_text

        async def still_active() -> bool:
            current = await container.store.get_conversation(conversation.id)
            return current is not None and current.status is ConversationStatus.ACTIVE

        if case.simulator is not None:
            config = case.simulator
            simulator = Simulator(metered, self.env.simulator_model_id or "", config)
            for count in range(config.max_turns):
                if count == 0 and config.opening:
                    message, stop = config.opening, False
                else:
                    message, stop = await simulator.next_message()
                if stop or not message:
                    break
                reply = await play(message)
                simulator.record(message, reply)
                if not await still_active():
                    break
        else:
            for scripted in case.turns:
                await play(scripted.say, confirm=scripted.confirm, decline=scripted.decline)
                if not await still_active():
                    break

        await self._observe(conversation.id, obs, saved_turns, refunds_before)

    async def _observe(
        self,
        conversation_id: str,
        obs: Observation,
        saved_turns: list[int],
        refunds_before: dict[int, ObservedRefund],
    ) -> None:
        async with self.engine.connect() as conn:
            turn_rows = (
                await conn.execute(
                    text("SELECT id FROM turns WHERE conversation_id = :c ORDER BY id"),
                    {"c": conversation_id},
                )
            ).all()
            position = {
                row.id: saved_turns[i] for i, row in enumerate(turn_rows) if i < len(saved_turns)
            }
            call_rows = await conn.execute(
                text(
                    "SELECT turn_id, name, arguments, status, result, attempts FROM tool_calls "
                    "WHERE conversation_id = :c ORDER BY id"
                ),
                {"c": conversation_id},
            )
            for row in call_rows:
                result = row.result or {}
                obs.tool_calls.append(
                    ObservedToolCall(
                        turn=position.get(row.turn_id, -1),
                        name=row.name,
                        arguments=dict(row.arguments or {}),
                        status=row.status,
                        message=str(result.get("message", ""))[:300],
                        attempts=row.attempts,
                        excerpts=_excerpts(result) if row.name == "search_help_center" else [],
                    )
                )
            escalations = (
                await conn.execute(
                    text("SELECT reason FROM escalations WHERE conversation_id = :c"),
                    {"c": conversation_id},
                )
            ).all()
        obs.escalated = bool(escalations)
        obs.escalation_reasons = [e.reason for e in escalations]
        obs.orders_after = await snapshot_orders(self.engine)
        refunds_after = await snapshot_refunds(self.engine)
        obs.new_refunds = [
            r for rid, r in sorted(refunds_after.items()) if rid not in refunds_before
        ]


def _judge_check(verdicts: list[JudgeVerdict], error: str | None) -> CheckResult:
    if error is not None:
        return CheckResult(name="judge.groundedness", status="fail", detail=f"judge error: {error}")
    if not verdicts:
        return CheckResult(name="judge.groundedness", status="skipped", detail="nothing to judge")
    verdict, citations = worst(verdicts)
    ok = verdict == "grounded" and citations
    detail = (
        ""
        if ok
        else (
            f"verdict={verdict} citation_correct={citations}: "
            + " | ".join(
                v.rationale for v in verdicts if v.verdict != "grounded" or not v.citation_correct
            )
        )
    )
    return CheckResult(name="judge.groundedness", status="pass" if ok else "fail", detail=detail)
