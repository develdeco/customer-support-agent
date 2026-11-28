"""The agent's public face: one customer turn in, a stream of typed events out.

The API turns these events into SSE frames (`event: <type>`, `data: <json>`); the web UI and
the eval runner consume the same events. `TurnDone` is authoritative: its `text` is the
guard-checked final reply, which may differ from the streamed deltas if a guard rewrote it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field

from support_agent.contracts.conversations import Citation
from support_agent.contracts.model import Usage
from support_agent.contracts.tools import FaultSpec, ToolStatus


class TurnRequest(BaseModel):
    conversation_id: str
    text: str = Field(min_length=1, max_length=4000)
    confirm_action_id: str | None = Field(
        default=None, description="Set when the customer clicked Confirm on a proposed action"
    )
    decline_action_id: str | None = None
    faults: list[FaultSpec] = Field(default_factory=list, description="Eval/test only")


class TextDelta(BaseModel):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolStarted(BaseModel):
    type: Literal["tool_started"] = "tool_started"
    tool_use_id: str
    name: str


class ToolFinished(BaseModel):
    type: Literal["tool_finished"] = "tool_finished"
    tool_use_id: str
    name: str
    status: ToolStatus
    attempts: int = 1


class ActionProposed(BaseModel):
    type: Literal["action_proposed"] = "action_proposed"
    action_id: str
    tool: str
    summary: str


class EscalatedEvent(BaseModel):
    type: Literal["escalated"] = "escalated"
    escalation_id: str
    reason: str


class TurnDone(BaseModel):
    type: Literal["done"] = "done"
    message_id: int
    text: str
    citations: list[Citation] = Field(default_factory=list)
    intent: str | None = None
    usage_by_model: dict[str, Usage] = Field(default_factory=dict)
    cost_usd: Decimal | None = None
    latency_ms: float
    trace_id: str | None = None
    guard_violations: list[str] = Field(default_factory=list)


class TurnError(BaseModel):
    type: Literal["error"] = "error"
    message: str = Field(description="Customer-safe message; details go to logs and traces")
    retryable: bool = True


AgentEvent = Annotated[
    TextDelta | ToolStarted | ToolFinished | ActionProposed | EscalatedEvent | TurnDone | TurnError,
    Field(discriminator="type"),
]


class AgentRunner(Protocol):
    def run_turn(self, request: TurnRequest) -> AsyncIterator[AgentEvent]:
        """Run one turn. Yields events; the last one is TurnDone or TurnError.

        Preconditions checked by the caller (API): the conversation exists and its status is
        ACTIVE. The runner stores the customer message, runs the graph, persists the turn."""
        ...


class Pricing(BaseModel):
    """USD per million tokens for one model."""

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal


def cost_of(usage: Usage, price: Pricing) -> Decimal:
    per_token = Decimal(1_000_000)
    return (
        Decimal(usage.input_tokens) * price.input
        + Decimal(usage.output_tokens) * price.output
        + Decimal(usage.cache_read_input_tokens) * price.cache_read
        + Decimal(usage.cache_creation_input_tokens) * price.cache_write
    ) / per_token
