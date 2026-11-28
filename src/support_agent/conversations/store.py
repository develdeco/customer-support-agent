"""Postgres-backed `ConversationStore`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from support_agent.contracts.conversations import (
    Citation,
    Conversation,
    ConversationStatus,
    Escalation,
    Outcome,
    Role,
    StoredMessage,
    TurnRecord,
)
from support_agent.contracts.model import MessageParam
from support_agent.contracts.tools import SessionState
from support_agent.db.engine import SessionFactory
from support_agent.db.models import (
    ConversationRow,
    EscalationRow,
    MessageRow,
    RetrievalRow,
    ToolCallRow,
    TurnRow,
)


def _now() -> datetime:
    return datetime.now(UTC)


class PostgresConversationStore:
    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    async def create_conversation(
        self, *, customer_id: int | None, state: SessionState
    ) -> Conversation:
        now = _now()
        row = ConversationRow(
            id=str(uuid.uuid4()),
            customer_id=customer_id,
            status=ConversationStatus.ACTIVE.value,
            outcome=Outcome.OPEN.value,
            state=state.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
        )
        async with self._sessions() as session, session.begin():
            session.add(row)
        return _conversation(row)

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        async with self._sessions() as session:
            row = await session.get(ConversationRow, conversation_id)
        return _conversation(row) if row else None

    async def add_message(
        self,
        conversation_id: str,
        role: Role,
        text: str,
        *,
        citations: list[Citation] | None = None,
        author: str | None = None,
    ) -> StoredMessage:
        row = MessageRow(
            conversation_id=conversation_id,
            role=role.value,
            text=text,
            citations=[c.model_dump() for c in citations or []],
            author=author,
            created_at=_now(),
        )
        async with self._sessions() as session, session.begin():
            session.add(row)
            await session.flush()
            await session.execute(
                update(ConversationRow)
                .where(ConversationRow.id == conversation_id)
                .values(updated_at=row.created_at)
            )
        return _message(row)

    async def list_messages(
        self, conversation_id: str, *, after_id: int | None = None
    ) -> list[StoredMessage]:
        query = select(MessageRow).where(MessageRow.conversation_id == conversation_id)
        if after_id is not None:
            query = query.where(MessageRow.id > after_id)
        async with self._sessions() as session:
            rows = (await session.execute(query.order_by(MessageRow.id))).scalars().all()
        return [_message(r) for r in rows]

    async def load_transcript(self, conversation_id: str) -> list[MessageParam]:
        async with self._sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(TurnRow.transcript)
                        .where(TurnRow.conversation_id == conversation_id)
                        .order_by(TurnRow.turn_index)
                    )
                )
                .scalars()
                .all()
            )
        return [message for transcript in rows for message in transcript]

    async def save_turn(self, turn: TurnRecord) -> StoredMessage:
        now = _now()
        async with self._sessions() as session, session.begin():
            next_index = (
                await session.execute(
                    select(func.coalesce(func.max(TurnRow.turn_index), -1) + 1).where(
                        TurnRow.conversation_id == turn.conversation_id
                    )
                )
            ).scalar_one()
            message = MessageRow(
                conversation_id=turn.conversation_id,
                role=Role.ASSISTANT.value,
                text=turn.assistant_text,
                citations=[c.model_dump() for c in turn.citations],
                created_at=now,
            )
            session.add(message)
            await session.flush()
            turn_row = TurnRow(
                conversation_id=turn.conversation_id,
                turn_index=next_index,
                user_message_id=turn.user_message_id,
                assistant_message_id=message.id,
                intent=turn.intent,
                transcript=turn.transcript,
                usage={m: u.model_dump() for m, u in turn.usage_by_model.items()},
                cost_usd=turn.cost_usd,
                latency_ms=turn.latency_ms,
                trace_id=turn.trace_id,
                guard_violations=turn.guard_violations,
                error=turn.error,
                created_at=now,
            )
            session.add(turn_row)
            await session.flush()
            message.turn_id = turn_row.id
            for call in turn.tool_calls:
                session.add(
                    ToolCallRow(
                        turn_id=turn_row.id,
                        conversation_id=turn.conversation_id,
                        tool_use_id=call.tool_use_id,
                        name=call.name,
                        arguments=call.arguments,
                        status=call.result.status.value,
                        result=call.result.model_dump(mode="json"),
                        attempts=call.attempts,
                        latency_ms=call.latency_ms,
                        started_at=call.started_at,
                    )
                )
            for retrieval in turn.retrievals:
                session.add(
                    RetrievalRow(
                        turn_id=turn_row.id,
                        conversation_id=turn.conversation_id,
                        tool_use_id=retrieval.tool_use_id,
                        query=retrieval.query,
                        relevant=retrieval.relevant,
                        results=retrieval.results,
                        created_at=now,
                    )
                )
            await session.execute(
                update(ConversationRow)
                .where(ConversationRow.id == turn.conversation_id)
                .values(
                    state=turn.state.model_dump(mode="json"),
                    customer_id=turn.state.customer_id,
                    updated_at=now,
                )
            )
        return _message(message)

    async def create_escalation(
        self, *, conversation_id: str, reason: str, summary: str, priority: str
    ) -> Escalation:
        row = EscalationRow(
            id=str(uuid.uuid4()),
            conversation_id=conversation_id,
            reason=reason,
            summary=summary,
            priority=priority,
            status="open",
            created_at=_now(),
        )
        async with self._sessions() as session, session.begin():
            session.add(row)
            await session.execute(
                update(ConversationRow)
                .where(ConversationRow.id == conversation_id)
                .values(
                    status=ConversationStatus.AWAITING_HUMAN.value,
                    outcome=Outcome.ESCALATED.value,
                    updated_at=row.created_at,
                )
            )
        return _escalation(row)

    async def set_status(
        self, conversation_id: str, status: ConversationStatus, *, outcome: Outcome | None = None
    ) -> None:
        values: dict[str, object] = {"status": status.value, "updated_at": _now()}
        if outcome is not None:
            values["outcome"] = outcome.value
        if status is ConversationStatus.CLOSED:
            values["closed_at"] = values["updated_at"]
        async with self._sessions() as session, session.begin():
            await session.execute(
                update(ConversationRow)
                .where(ConversationRow.id == conversation_id)
                .values(**values)
            )


class StoreEscalator:
    """`Escalator` backed by the conversation store (used by the escalate_to_human tool)."""

    def __init__(self, store: PostgresConversationStore) -> None:
        self._store = store

    async def escalate(
        self, *, conversation_id: str, reason: str, summary: str, priority: str
    ) -> str:
        escalation = await self._store.create_escalation(
            conversation_id=conversation_id, reason=reason, summary=summary, priority=priority
        )
        return escalation.id


def _conversation(row: ConversationRow) -> Conversation:
    return Conversation(
        id=row.id,
        customer_id=row.customer_id,
        status=ConversationStatus(row.status),
        outcome=Outcome(row.outcome),
        state=SessionState.model_validate(row.state),
        created_at=row.created_at,
        updated_at=row.updated_at,
        closed_at=row.closed_at,
    )


def _message(row: MessageRow) -> StoredMessage:
    return StoredMessage(
        id=row.id,
        conversation_id=row.conversation_id,
        role=Role(row.role),
        text=row.text,
        citations=[Citation.model_validate(c) for c in row.citations or []],
        author=row.author,
        turn_id=row.turn_id,
        created_at=row.created_at,
    )


def _escalation(row: EscalationRow) -> Escalation:
    return Escalation(
        id=row.id,
        conversation_id=row.conversation_id,
        reason=row.reason,
        summary=row.summary,
        priority=row.priority,
        status=row.status,
        claimed_by=row.claimed_by,
        created_at=row.created_at,
        resolved_at=row.resolved_at,
    )
