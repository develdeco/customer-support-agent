"""Conversation review: list rows with computed outcome and metrics, and a per-turn timeline."""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select, update

from support_agent.contracts.conversations import (
    Citation,
    ConversationStatus,
    Outcome,
    StoredMessage,
)
from support_agent.contracts.model import Usage
from support_agent.contracts.tools import SessionState
from support_agent.conversations.handoff import NotFoundError
from support_agent.conversations.outcome import compute_outcome
from support_agent.conversations.store import PostgresConversationStore
from support_agent.db.engine import SessionFactory
from support_agent.db.models import (
    ConversationRow,
    CustomerRow,
    EscalationRow,
    MessageRow,
    RetrievalRow,
    ToolCallRow,
    TurnRow,
)

TraceUrl = Callable[[str | None], str | None]
LIST_LIMIT = 500


class ReviewRow(BaseModel):
    id: str
    customer_name: str | None
    customer_email: str | None
    status: ConversationStatus
    outcome: Outcome
    escalated: bool = Field(description="A handoff happened, even if a human later resolved it")
    turn_count: int
    tool_call_count: int
    source_article_ids: list[str]
    total_cost_usd: Decimal | None = Field(description="None when any turn has no price")
    latency_p50_ms: float | None
    latency_max_ms: float | None
    created_at: datetime
    updated_at: datetime
    trace_id: str | None
    trace_url: str | None


class ToolCallView(BaseModel):
    tool_use_id: str
    name: str
    arguments: dict[str, Any]
    status: str
    result: dict[str, Any]
    attempts: int
    latency_ms: float


class RetrievalView(BaseModel):
    tool_use_id: str
    query: str
    relevant: bool
    results: list[dict[str, Any]]


class TurnView(BaseModel):
    turn_id: int
    index: int
    customer_message: str
    intent: str | None
    tool_calls: list[ToolCallView]
    retrievals: list[RetrievalView]
    guard_violations: list[str]
    usage_by_model: dict[str, Usage]
    cost_usd: Decimal | None
    latency_ms: float
    assistant_reply: str
    citations: list[Citation]
    error: str | None
    trace_id: str | None
    trace_url: str | None
    created_at: datetime


class EscalationView(BaseModel):
    id: str
    reason: str
    priority: str
    summary: str
    status: str
    claimed_by: str | None
    created_at: datetime
    resolved_at: datetime | None


class ReviewDetail(BaseModel):
    conversation: ReviewRow
    turns: list[TurnView]
    escalations: list[EscalationView]
    messages: list[StoredMessage]


def _now() -> datetime:
    return datetime.now(UTC)


class ReviewService:
    def __init__(
        self, sessions: SessionFactory, store: PostgresConversationStore, trace_url: TraceUrl
    ) -> None:
        self._sessions = sessions
        self._store = store
        self._trace_url = trace_url

    async def list_conversations(
        self, *, outcome: Outcome | None = None, now: datetime | None = None
    ) -> list[ReviewRow]:
        now = now or _now()
        async with self._sessions() as session:
            convs = (
                (
                    await session.execute(
                        select(ConversationRow)
                        .order_by(ConversationRow.created_at.desc())
                        .limit(LIST_LIMIT)
                    )
                )
                .scalars()
                .all()
            )
            ids = [c.id for c in convs]
            customers = await self._customers(session, convs)
            turns = await self._group(session, TurnRow, ids, TurnRow.turn_index)
            calls = await self._group(session, ToolCallRow, ids, ToolCallRow.id)
            retrievals = await self._group(session, RetrievalRow, ids, RetrievalRow.id)
            escalations = await self._group(session, EscalationRow, ids, EscalationRow.created_at)
        rows = [
            self._row(
                c,
                customers.get(c.customer_id) if c.customer_id else None,
                turns.get(c.id, []),
                len(calls.get(c.id, [])),
                retrievals.get(c.id, []),
                escalations.get(c.id, []),
                now,
            )
            for c in convs
        ]
        await self._persist(rows, {c.id: c.outcome for c in convs})
        return [r for r in rows if outcome is None or r.outcome is outcome]

    async def get_detail(
        self, conversation_id: str, *, now: datetime | None = None
    ) -> ReviewDetail:
        now = now or _now()
        async with self._sessions() as session:
            conv = await session.get(ConversationRow, conversation_id)
            if conv is None:
                raise NotFoundError("conversation not found")
            customer = (
                await session.get(CustomerRow, conv.customer_id) if conv.customer_id else None
            )
            turns = await self._group(session, TurnRow, [conv.id], TurnRow.turn_index)
            calls = await self._group(session, ToolCallRow, [conv.id], ToolCallRow.id)
            retrievals = await self._group(session, RetrievalRow, [conv.id], RetrievalRow.id)
            escalations = await self._group(
                session, EscalationRow, [conv.id], EscalationRow.created_at
            )
            msg_rows = (
                (
                    await session.execute(
                        select(MessageRow)
                        .where(MessageRow.conversation_id == conv.id)
                        .order_by(MessageRow.id)
                    )
                )
                .scalars()
                .all()
            )
        row = self._row(
            conv,
            customer,
            turns.get(conv.id, []),
            len(calls.get(conv.id, [])),
            retrievals.get(conv.id, []),
            escalations.get(conv.id, []),
            now,
        )
        await self._persist([row], {conv.id: conv.outcome})
        by_id = {m.id: m for m in msg_rows}
        calls_by_turn: dict[int, list[ToolCallRow]] = defaultdict(list)
        for call in calls.get(conv.id, []):
            calls_by_turn[call.turn_id].append(call)
        retrievals_by_turn: dict[int, list[RetrievalRow]] = defaultdict(list)
        for retrieval in retrievals.get(conv.id, []):
            retrievals_by_turn[retrieval.turn_id].append(retrieval)
        turn_views = []
        for t in turns.get(conv.id, []):
            user = by_id.get(t.user_message_id)
            assistant = by_id.get(t.assistant_message_id) if t.assistant_message_id else None
            turn_views.append(
                TurnView(
                    turn_id=t.id,
                    index=t.turn_index,
                    customer_message=user.text if user else "",
                    intent=t.intent,
                    tool_calls=[
                        ToolCallView(
                            tool_use_id=c.tool_use_id,
                            name=c.name,
                            arguments=c.arguments,
                            status=c.status,
                            result=c.result,
                            attempts=c.attempts,
                            latency_ms=c.latency_ms,
                        )
                        for c in calls_by_turn.get(t.id, [])
                    ],
                    retrievals=[
                        RetrievalView(
                            tool_use_id=r.tool_use_id,
                            query=r.query,
                            relevant=r.relevant,
                            results=r.results,
                        )
                        for r in retrievals_by_turn.get(t.id, [])
                    ],
                    guard_violations=list(t.guard_violations or []),
                    usage_by_model={m: Usage.model_validate(u) for m, u in (t.usage or {}).items()},
                    cost_usd=t.cost_usd,
                    latency_ms=t.latency_ms,
                    assistant_reply=assistant.text if assistant else "",
                    citations=[Citation.model_validate(c) for c in (assistant.citations or [])]
                    if assistant
                    else [],
                    error=t.error,
                    trace_id=t.trace_id,
                    trace_url=self._trace_url(t.trace_id),
                    created_at=t.created_at,
                )
            )
        messages = await self._store.list_messages(conversation_id)
        return ReviewDetail(
            conversation=row,
            turns=turn_views,
            escalations=[
                EscalationView(
                    id=e.id,
                    reason=e.reason,
                    priority=e.priority,
                    summary=e.summary,
                    status=e.status,
                    claimed_by=e.claimed_by,
                    created_at=e.created_at,
                    resolved_at=e.resolved_at,
                )
                for e in escalations.get(conv.id, [])
            ],
            messages=messages,
        )

    # --- helpers -----------------------------------------------------------------

    @staticmethod
    async def _customers(session: Any, convs: Sequence[ConversationRow]) -> dict[int, CustomerRow]:
        customer_ids = {c.customer_id for c in convs if c.customer_id}
        if not customer_ids:
            return {}
        found = (
            (await session.execute(select(CustomerRow).where(CustomerRow.id.in_(customer_ids))))
            .scalars()
            .all()
        )
        return {c.id: c for c in found}

    @staticmethod
    async def _group(session: Any, model: Any, ids: list[str], order: Any) -> dict[str, list[Any]]:
        if not ids:
            return {}
        rows = (
            (
                await session.execute(
                    select(model).where(model.conversation_id.in_(ids)).order_by(order)
                )
            )
            .scalars()
            .all()
        )
        grouped: dict[str, list[Any]] = defaultdict(list)
        for r in rows:
            grouped[r.conversation_id].append(r)
        return grouped

    def _row(
        self,
        conv: ConversationRow,
        customer: CustomerRow | None,
        turns: list[TurnRow],
        tool_call_count: int,
        retrievals: list[RetrievalRow],
        escalations: list[EscalationRow],
        now: datetime,
    ) -> ReviewRow:
        outcome = compute_outcome(
            status=ConversationStatus(conv.status),
            stored=Outcome(conv.outcome),
            state=SessionState.model_validate(conv.state),
            escalation_statuses=[e.status for e in escalations],
            turn_count=len(turns),
            last_turn_error=bool(turns and turns[-1].error),
            updated_at=conv.updated_at,
            now=now,
        )
        sources: list[str] = []
        for r in retrievals:
            for hit in r.results:
                article_id = hit.get("article_id")
                if article_id and article_id not in sources:
                    sources.append(article_id)
        costs = [t.cost_usd for t in turns]
        total: Decimal | None = (
            None if any(c is None for c in costs) else sum((c for c in costs if c), Decimal(0))
        )
        latencies = [t.latency_ms for t in turns]
        last_trace = next((t.trace_id for t in reversed(turns) if t.trace_id), None)
        return ReviewRow(
            id=conv.id,
            customer_name=customer.name if customer else None,
            customer_email=customer.email if customer else None,
            status=ConversationStatus(conv.status),
            outcome=outcome,
            escalated=bool(escalations),
            turn_count=len(turns),
            tool_call_count=tool_call_count,
            source_article_ids=sources,
            total_cost_usd=total,
            latency_p50_ms=statistics.median(latencies) if latencies else None,
            latency_max_ms=max(latencies) if latencies else None,
            created_at=conv.created_at,
            updated_at=conv.updated_at,
            trace_id=last_trace,
            trace_url=self._trace_url(last_trace),
        )

    async def _persist(self, rows: list[ReviewRow], stored: dict[str, str]) -> None:
        """Write computed outcomes back when they differ (final ones in practice)."""
        changed = [r for r in rows if r.outcome.value != stored.get(r.id)]
        if not changed:
            return
        async with self._sessions() as session, session.begin():
            for r in changed:
                await session.execute(
                    update(ConversationRow)
                    .where(ConversationRow.id == r.id)
                    .values(outcome=r.outcome.value)
                )
