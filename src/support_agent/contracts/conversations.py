"""Conversations, messages, turns and escalations: what the API, inbox and review screens read."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field

from support_agent.contracts.model import MessageParam, Usage
from support_agent.contracts.tools import RetrievalRecord, SessionState, ToolCallRecord


class ConversationStatus(StrEnum):
    ACTIVE = "active"  # the AI agent handles customer messages
    AWAITING_HUMAN = "awaiting_human"  # escalated, waiting in the inbox; the agent stays out
    HUMAN_ACTIVE = "human_active"  # a human agent claimed it
    CLOSED = "closed"


class Outcome(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    ESCALATED = "escalated"
    ABANDONED = "abandoned"


class Role(StrEnum):
    CUSTOMER = "customer"
    ASSISTANT = "assistant"
    HUMAN_AGENT = "human_agent"
    SYSTEM = "system"  # visible notices such as "Transferred to a human agent"


class Citation(BaseModel):
    article_id: str
    title: str
    slug: str


class Conversation(BaseModel):
    id: str
    customer_id: int | None
    status: ConversationStatus
    outcome: Outcome
    state: SessionState
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None


class StoredMessage(BaseModel):
    id: int
    conversation_id: str
    role: Role
    text: str
    citations: list[Citation] = Field(default_factory=list)
    author: str | None = Field(default=None, description="Human agent display name")
    turn_id: int | None = None
    created_at: datetime


class TurnRecord(BaseModel):
    """Everything one agent turn produced. Persisted atomically by `ConversationStore.save_turn`."""

    conversation_id: str
    user_message_id: int
    intent: str | None = None
    assistant_text: str
    citations: list[Citation] = Field(default_factory=list)
    transcript: list[MessageParam] = Field(
        description="Anthropic messages this turn appended (user text, assistant blocks incl. "
        "thinking, tool results), replayed unchanged on later turns"
    )
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    retrievals: list[RetrievalRecord] = Field(default_factory=list)
    usage_by_model: dict[str, Usage] = Field(default_factory=dict)
    cost_usd: Decimal | None = Field(default=None, description="None when a model has no price")
    latency_ms: float
    trace_id: str | None = None
    guard_violations: list[str] = Field(default_factory=list)
    error: str | None = None
    state: SessionState
    escalation_id: str | None = None


class Escalation(BaseModel):
    id: str
    conversation_id: str
    reason: str
    summary: str
    priority: str
    status: str  # open | claimed | resolved
    claimed_by: str | None = None
    created_at: datetime
    resolved_at: datetime | None = None


class ConversationStore(Protocol):
    async def create_conversation(
        self, *, customer_id: int | None, state: SessionState
    ) -> Conversation: ...

    async def get_conversation(self, conversation_id: str) -> Conversation | None: ...

    async def add_message(
        self,
        conversation_id: str,
        role: Role,
        text: str,
        *,
        citations: list[Citation] | None = None,
        author: str | None = None,
    ) -> StoredMessage: ...

    async def list_messages(
        self, conversation_id: str, *, after_id: int | None = None
    ) -> list[StoredMessage]: ...

    async def load_transcript(self, conversation_id: str) -> list[MessageParam]:
        """Concatenated `TurnRecord.transcript` of all earlier turns, in order."""
        ...

    async def save_turn(self, turn: TurnRecord) -> StoredMessage:
        """Persist the turn, its tool calls and retrievals, the assistant message and the new
        session state in one transaction. Returns the stored assistant message."""
        ...

    async def create_escalation(
        self, *, conversation_id: str, reason: str, summary: str, priority: str
    ) -> Escalation:
        """Also moves the conversation to AWAITING_HUMAN and sets outcome ESCALATED."""
        ...

    async def set_status(
        self, conversation_id: str, status: ConversationStatus, *, outcome: Outcome | None = None
    ) -> None: ...
