"""Human handoff: the inbox queries and the claim / reply / resolve / end-chat operations."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select, update

from support_agent.contracts.conversations import (
    ConversationStatus,
    Outcome,
    Role,
    StoredMessage,
)
from support_agent.conversations.store import PostgresConversationStore
from support_agent.db.engine import SessionFactory
from support_agent.db.models import (
    ConversationRow,
    CustomerRow,
    EscalationRow,
    MessageRow,
)

HANDOFF_STATUSES = (ConversationStatus.AWAITING_HUMAN.value, ConversationStatus.HUMAN_ACTIVE.value)
_PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}


class NotFoundError(Exception):
    """The conversation (or its open handoff) does not exist."""


class ConflictError(Exception):
    """The operation does not fit the conversation's current state."""


class InboxItem(BaseModel):
    conversation_id: str
    escalation_id: str
    status: ConversationStatus
    reason: str
    priority: str
    summary: str
    escalation_status: str  # open | claimed | resolved
    claimed_by: str | None
    claimed_by_me: bool
    escalated_at: datetime
    waiting_seconds: float
    customer_name: str | None
    customer_email: str | None
    message_count: int
    last_message: str | None


class InboxDetail(BaseModel):
    item: InboxItem
    messages: list[StoredMessage]


def _now() -> datetime:
    return datetime.now(UTC)


class HandoffService:
    def __init__(self, sessions: SessionFactory, store: PostgresConversationStore) -> None:
        self._sessions = sessions
        self._store = store

    # --- inbox reads -------------------------------------------------------------

    async def list_inbox(
        self, agent_id: str | None = None, *, now: datetime | None = None
    ) -> list[InboxItem]:
        now = now or _now()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(ConversationRow, EscalationRow, CustomerRow)
                    .join(EscalationRow, EscalationRow.conversation_id == ConversationRow.id)
                    .outerjoin(CustomerRow, CustomerRow.id == ConversationRow.customer_id)
                    .where(
                        ConversationRow.status.in_(HANDOFF_STATUSES),
                        EscalationRow.status.in_(("open", "claimed")),
                    )
                )
            ).all()
            latest: dict[str, tuple[ConversationRow, EscalationRow, CustomerRow | None]] = {}
            for conv, esc, customer in rows:
                current = latest.get(conv.id)
                if current is None or esc.created_at > current[1].created_at:
                    latest[conv.id] = (conv, esc, customer)
            items = [
                await self._item(session, conv, esc, customer, now, agent_id)
                for conv, esc, customer in latest.values()
            ]
        items.sort(key=lambda i: (_PRIORITY_ORDER.get(i.priority, 1), i.escalated_at))
        return items

    async def get_detail(
        self, conversation_id: str, agent_id: str | None = None, *, now: datetime | None = None
    ) -> InboxDetail:
        now = now or _now()
        async with self._sessions() as session:
            conv = await session.get(ConversationRow, conversation_id)
            if conv is None:
                raise NotFoundError("conversation not found")
            esc = await self._latest_escalation(session, conversation_id)
            if esc is None:
                raise NotFoundError("conversation has no handoff")
            customer = (
                await session.get(CustomerRow, conv.customer_id) if conv.customer_id else None
            )
            item = await self._item(session, conv, esc, customer, now, agent_id)
        messages = await self._store.list_messages(conversation_id)
        return InboxDetail(item=item, messages=messages)

    # --- inbox writes ------------------------------------------------------------

    async def claim(self, conversation_id: str, agent_id: str, agent_name: str) -> InboxItem:
        async with self._sessions() as session, session.begin():
            conv = await session.get(ConversationRow, conversation_id, with_for_update=True)
            if conv is None:
                raise NotFoundError("conversation not found")
            esc = await self._latest_escalation(session, conversation_id)
            if esc is None or esc.status == "resolved" or conv.status not in HANDOFF_STATUSES:
                raise ConflictError("conversation is not waiting for a human")
            if esc.status == "claimed":
                if esc.claimed_by_id != agent_id:
                    raise ConflictError(f"already claimed by {esc.claimed_by}")
                joined = False
            else:
                esc.status = "claimed"
                esc.claimed_by = agent_name
                esc.claimed_by_id = agent_id
                joined = True
            conv.status = ConversationStatus.HUMAN_ACTIVE.value
            conv.updated_at = _now()
        if joined:
            await self._store.add_message(
                conversation_id, Role.SYSTEM, f"{agent_name} joined the conversation."
            )
        return (await self.get_detail(conversation_id, agent_id)).item

    async def reply(
        self, conversation_id: str, agent_id: str, agent_name: str, text: str
    ) -> StoredMessage:
        async with self._sessions() as session:
            conv = await session.get(ConversationRow, conversation_id)
            if conv is None:
                raise NotFoundError("conversation not found")
            esc = await self._latest_escalation(session, conversation_id)
            if conv.status == ConversationStatus.CLOSED.value:
                raise ConflictError("conversation is closed")
            if conv.status != ConversationStatus.HUMAN_ACTIVE.value or esc is None:
                raise ConflictError("claim the conversation before replying")
            if esc.claimed_by_id != agent_id:
                raise ConflictError(f"claimed by {esc.claimed_by}")
        return await self._store.add_message(
            conversation_id, Role.HUMAN_AGENT, text, author=agent_name
        )

    async def resolve(self, conversation_id: str, agent_id: str, agent_name: str) -> None:
        now = _now()
        async with self._sessions() as session, session.begin():
            conv = await session.get(ConversationRow, conversation_id, with_for_update=True)
            if conv is None:
                raise NotFoundError("conversation not found")
            esc = await self._latest_escalation(session, conversation_id)
            if esc is None or conv.status not in HANDOFF_STATUSES:
                raise ConflictError("conversation is not in the inbox")
            if esc.status == "claimed" and esc.claimed_by_id != agent_id:
                raise ConflictError(f"claimed by {esc.claimed_by}")
            await session.execute(
                update(EscalationRow)
                .where(
                    EscalationRow.conversation_id == conversation_id,
                    EscalationRow.status.in_(("open", "claimed")),
                )
                .values(
                    status="resolved",
                    resolved_at=now,
                    claimed_by=esc.claimed_by or agent_name,
                    claimed_by_id=esc.claimed_by_id or agent_id,
                )
            )
        await self._store.set_status(
            conversation_id, ConversationStatus.CLOSED, outcome=Outcome.RESOLVED
        )
        await self._store.add_message(
            conversation_id, Role.SYSTEM, f"{agent_name} marked this conversation as resolved."
        )

    async def end_chat(self, conversation_id: str, *, solved: bool) -> ConversationStatus:
        """Customer ends the chat and answers "Did this solve your problem?"."""
        async with self._sessions() as session:
            conv = await session.get(ConversationRow, conversation_id)
            if conv is None:
                raise NotFoundError("conversation not found")
            if conv.status == ConversationStatus.CLOSED.value:
                return ConversationStatus.CLOSED
            escalated = await self._latest_escalation(session, conversation_id) is not None
            if escalated:
                # A handoff still open or claimed ends with the chat, but it was not resolved by
                # a human, so it is "closed", not "resolved": the outcome stays ESCALATED.
                await session.execute(
                    update(EscalationRow)
                    .where(
                        EscalationRow.conversation_id == conversation_id,
                        EscalationRow.status.in_(("open", "claimed")),
                    )
                    .values(status="closed", resolved_at=_now())
                )
                await session.commit()
        # A handoff keeps its ESCALATED outcome; otherwise the answer is the outcome.
        outcome = (
            Outcome.ESCALATED if escalated else (Outcome.RESOLVED if solved else Outcome.ABANDONED)
        )
        await self._store.set_status(conversation_id, ConversationStatus.CLOSED, outcome=outcome)
        answer = "solved" if solved else "not solved"
        await self._store.add_message(
            conversation_id, Role.SYSTEM, f"Chat ended. The customer said the problem was {answer}."
        )
        return ConversationStatus.CLOSED

    # --- helpers -----------------------------------------------------------------

    @staticmethod
    async def _latest_escalation(session, conversation_id: str) -> EscalationRow | None:  # type: ignore[no-untyped-def]
        return (
            (
                await session.execute(
                    select(EscalationRow)
                    .where(EscalationRow.conversation_id == conversation_id)
                    .order_by(EscalationRow.created_at.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )

    @staticmethod
    async def _item(
        session,  # type: ignore[no-untyped-def]
        conv: ConversationRow,
        esc: EscalationRow,
        customer: CustomerRow | None,
        now: datetime,
        agent_id: str | None = None,
    ) -> InboxItem:
        last = (
            (
                await session.execute(
                    select(MessageRow)
                    .where(MessageRow.conversation_id == conv.id)
                    .order_by(MessageRow.id.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )
        count = len(
            (
                await session.execute(
                    select(MessageRow.id).where(MessageRow.conversation_id == conv.id)
                )
            ).all()
        )
        return InboxItem(
            conversation_id=conv.id,
            escalation_id=esc.id,
            status=ConversationStatus(conv.status),
            reason=esc.reason,
            priority=esc.priority,
            summary=esc.summary,
            escalation_status=esc.status,
            claimed_by=esc.claimed_by,
            claimed_by_me=bool(agent_id and esc.claimed_by_id == agent_id),
            escalated_at=esc.created_at,
            waiting_seconds=max(0.0, (now - esc.created_at).total_seconds()),
            customer_name=customer.name if customer else None,
            customer_email=customer.email if customer else None,
            message_count=count,
            last_message=last.text[:140] if last else None,
        )
