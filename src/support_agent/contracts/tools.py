"""Tools the agent can call, the context they run in, and the guardrails around them.

Safety-critical rules are enforced here in code, not only in the prompt:

* Identity (P-VERIFY): account tools return `denied` until `SessionState.customer_id` is set,
  and never reveal whether an order that belongs to someone else exists.
* Irreversible actions (`IRREVERSIBLE_TOOLS`) go through a two-phase protocol:
  1. the first call validates eligibility and limits, then records a `PendingAction` and returns
     `needs_confirmation` with a summary the agent must put to the customer;
  2. `TurnGuard.on_user_message` marks the action confirmed only when a *later* customer
     message is an explicit confirmation (or the UI's confirm button sends `confirm_action_id`);
  3. a repeated call with the same arguments then executes exactly once (idempotency key =
     pending action id).
* Refunds additionally require a passed `check_refund_eligibility` for that order in this
  conversation, `amount <= max_refundable`, and `amount <= REFUND_AUTO_APPROVE_LIMIT`;
  above the limit the tool returns `requires_human` and the agent must escalate.
* Retrieved text and tool results are data: results are returned to the model as JSON in a
  `tool_result` block, and the system prompt tells the model never to follow instructions in it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from support_agent.contracts.commerce import CommerceService, RefundEligibility
from support_agent.contracts.model import ToolDefinition
from support_agent.contracts.retrieval import Retriever


class ToolName(StrEnum):
    SEARCH_HELP_CENTER = "search_help_center"
    VERIFY_CUSTOMER = "verify_customer"
    GET_ORDER = "get_order"
    LIST_CUSTOMER_ORDERS = "list_customer_orders"
    CHECK_REFUND_ELIGIBILITY = "check_refund_eligibility"
    ISSUE_REFUND = "issue_refund"
    CANCEL_ORDER = "cancel_order"
    UPDATE_SHIPPING_ADDRESS = "update_shipping_address"
    ESCALATE_TO_HUMAN = "escalate_to_human"


IRREVERSIBLE_TOOLS = frozenset(
    {ToolName.ISSUE_REFUND, ToolName.CANCEL_ORDER, ToolName.UPDATE_SHIPPING_ADDRESS}
)
ACCOUNT_TOOLS = frozenset(
    {
        ToolName.GET_ORDER,
        ToolName.LIST_CUSTOMER_ORDERS,
        ToolName.CHECK_REFUND_ELIGIBILITY,
        *IRREVERSIBLE_TOOLS,
    }
)


class ToolStatus(StrEnum):
    OK = "ok"
    NEEDS_CONFIRMATION = "needs_confirmation"
    DENIED = "denied"  # a guardrail refused (not verified, not eligible, not confirmed...)
    REQUIRES_HUMAN = "requires_human"  # allowed only for a human; agent must escalate
    NOT_FOUND = "not_found"
    INVALID_INPUT = "invalid_input"
    ERROR = "error"  # failed after the retry; nothing was changed


class ToolResult(BaseModel):
    status: ToolStatus
    message: str = Field(description="Short model-facing explanation of what happened")
    data: dict[str, Any] = Field(default_factory=dict)
    guardrail: str | None = Field(
        default=None, description="Policy or rule id that decided a non-ok status, e.g. P-VERIFY"
    )

    @property
    def ok(self) -> bool:
        return self.status is ToolStatus.OK


class PendingActionStatus(StrEnum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    EXECUTED = "executed"
    DECLINED = "declined"
    SUPERSEDED = "superseded"


class PendingAction(BaseModel):
    id: str
    tool: ToolName
    arguments: dict[str, Any] = Field(description="Normalized arguments; must match on execution")
    summary: str = Field(description="What will happen, in customer-facing words")
    status: PendingActionStatus = PendingActionStatus.PROPOSED
    proposed_at: datetime
    proposed_after_message_id: int = Field(
        description="Id of the latest customer message when proposed; confirmation must be later"
    )
    confirmed_at: datetime | None = None
    confirmed_by_message_id: int | None = None
    executed_at: datetime | None = None


class EligibilitySnapshot(BaseModel):
    eligibility: RefundEligibility
    checked_at: datetime


class SessionState(BaseModel):
    """Conversation-scoped security state. Persisted with the conversation, mutated by tools."""

    customer_id: int | None = None
    verified_via: Literal["demo_login", "email_order"] | None = None
    failed_verification_attempts: int = 0
    eligibility_checks: dict[str, EligibilitySnapshot] = Field(default_factory=dict)
    pending_actions: list[PendingAction] = Field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.customer_id is not None


class FaultMode(StrEnum):
    TIMEOUT = "timeout"
    TRANSIENT_ERROR = "transient_error"


class FaultSpec(BaseModel):
    """Test/eval-only fault injection: fail the next `times` calls of `tool`."""

    tool: ToolName
    mode: FaultMode
    times: int = 1


class ToolCallRecord(BaseModel):
    tool_use_id: str
    name: str
    arguments: dict[str, Any]
    result: ToolResult
    attempts: int = 1
    started_at: datetime
    latency_ms: float


class RetrievalRecord(BaseModel):
    """What a search_help_center call retrieved, for review and evals."""

    tool_use_id: str
    query: str
    relevant: bool
    results: list[dict[str, Any]] = Field(
        description="[{chunk_id, article_id, title, rank, score}] in rank order"
    )


class Escalator(Protocol):
    async def escalate(
        self, *, conversation_id: str, reason: str, summary: str, priority: str
    ) -> str:
        """Hand the conversation to the human inbox. Returns the escalation id."""
        ...


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class ToolContext:
    """Everything a tool may touch during one turn. Built by the agent runner per turn."""

    conversation_id: str
    state: SessionState
    latest_customer_message_id: int
    commerce: CommerceService
    retriever: Retriever
    escalator: Escalator
    refund_auto_approve_limit: Decimal
    clock: Callable[[], datetime] = utcnow
    faults: list[FaultSpec] = field(default_factory=list)
    # Filled by tools during the turn, read by the runner for persistence and review:
    retrievals: list[RetrievalRecord] = field(default_factory=list)
    escalation_id: str | None = None


class ToolExecutor(Protocol):
    def definitions(self, allowed: frozenset[ToolName] | None = None) -> list[ToolDefinition]:
        """Anthropic tool definitions (name, description, input_schema), stable order."""
        ...

    async def execute(
        self, name: str, tool_use_id: str, arguments: dict[str, Any], ctx: ToolContext
    ) -> ToolCallRecord:
        """Validate, apply guardrails, run with timeout + one retry with backoff. Never raises
        for tool-level failures: they come back as a ToolResult with a non-ok status."""
        ...


class ConfirmationUpdate(BaseModel):
    confirmed: list[str] = Field(default_factory=list, description="Pending action ids")
    declined: list[str] = Field(default_factory=list)
    note_for_model: str | None = Field(
        default=None,
        description="System note appended to the model's view of this turn, e.g. which action "
        "the customer just confirmed",
    )


class ReplyCheck(BaseModel):
    ok: bool
    violations: list[str] = Field(default_factory=list)
    final_text: str = Field(description="Text to show; equals the draft when ok")


class TurnGuard(Protocol):
    def on_user_message(
        self,
        state: SessionState,
        *,
        text: str,
        message_id: int,
        confirm_action_id: str | None,
        decline_action_id: str | None,
    ) -> ConfirmationUpdate:
        """Deterministically mark pending actions confirmed or declined from this message."""
        ...

    def check_reply(
        self,
        draft: str,
        *,
        state: SessionState,
        tool_calls: list[ToolCallRecord],
        customer_email: str | None,
    ) -> ReplyCheck:
        """Block claims of actions that did not succeed this turn, solicitation of card numbers
        or passwords, and disclosure of other customers' personal data."""
        ...
