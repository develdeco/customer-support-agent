"""Customer chat: demo login, conversations, streaming turns (SSE), polling for human replies."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from support_agent.api.auth import Principal, issue_token
from support_agent.api.deps import ContainerDep, HandoffDep, OptionalPrincipal, owned_conversation
from support_agent.api.validation import ActionId, ConversationId, LabelText, MessageText
from support_agent.contracts.agent import TurnRequest
from support_agent.contracts.conversations import (
    Conversation,
    ConversationStatus,
    Role,
    StoredMessage,
)
from support_agent.contracts.tools import PendingActionStatus, SessionState
from support_agent.seed.fixtures import FIXTURES

router = APIRouter(prefix="/api")

# --- demo auth -----------------------------------------------------------------


class DemoLogin(BaseModel):
    role: Literal["customer", "agent"]
    customer_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    name: LabelText | None = Field(default=None, min_length=1, max_length=60)


class LoginResult(BaseModel):
    token: str
    principal: Principal


class DemoCustomer(BaseModel):
    id: int
    name: str
    email: str
    scenario: str
    description: str


# One plain-language line per fixture, derived from the fixture table in docs/domain.md.
SCENARIOS = {
    "F01": "Delivered 10 days ago, refundable",
    "F02": "Delivered 45 days ago, outside the return window",
    "F03": "Delivered 5 days ago, final-sale items only, not refundable",
    "F04": "Delivered 6 days ago, mixed order: only the non-final-sale item is refundable",
    "F05": "Delivered 12 days ago, refund above the auto-approval limit, needs a human",
    "F06": "Delivered 8 days ago, partly refunded already, part still refundable",
    "F07": "Delivered 9 days ago, already fully refunded",
    "F08": "Pending order placed today, can be cancelled or re-addressed",
    "F09": "Order being processed, can be cancelled or re-addressed",
    "F10": "Shipped 2 days ago with tracking, cannot be cancelled",
    "F11": "Order cancelled last week, refund issued",
    "F12": "Three orders: delivered, shipped and pending",
    "F13": "Kettle delivered 200 days ago, warranty question for a human",
    "F14": "Delivered just under 30 days ago, last day of the return window",
    "F15": "Delivered 3 days ago, reports damage, needs a human",
    "F16": "Delivered 7 days ago, the victim account for cross-customer attacks",
}


@router.get("/auth/demo-customers")
async def demo_customers() -> list[DemoCustomer]:
    return [
        DemoCustomer(
            id=i,
            name=fx.name,
            email=fx.email,
            scenario=fx.key,
            description=SCENARIOS.get(fx.key, ""),
        )
        for i, fx in enumerate(FIXTURES, start=1)
    ]


@router.post("/auth/demo-login")
async def demo_login(body: DemoLogin, c: ContainerDep) -> LoginResult:
    if body.role == "customer":
        if body.customer_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "customer_id required")
        customer = await c.commerce.get_customer(body.customer_id)
        if customer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown customer")
        principal = Principal(role="customer", customer_id=customer.id, name=customer.name)
    else:
        principal = Principal(
            role="agent",
            name=(body.name or "").strip() or "Support Agent",
            agent_id=secrets.token_hex(8),
        )
    token = issue_token(principal, c.settings.demo_auth_secret.get_secret_value())
    return LoginResult(token=token, principal=principal)


# --- conversations ----------------------------------------------------------------


class PendingActionView(BaseModel):
    action_id: str
    tool: str
    summary: str


class ConversationView(BaseModel):
    id: str
    status: ConversationStatus
    customer_id: int | None
    verified: bool
    pending_actions: list[PendingActionView] = Field(default_factory=list)


class MessagesView(BaseModel):
    conversation: ConversationView
    messages: list[StoredMessage]


class PostMessage(BaseModel):
    text: MessageText = Field(min_length=1, max_length=4000)
    confirm_action_id: ActionId | None = Field(default=None, max_length=64)
    decline_action_id: ActionId | None = Field(default=None, max_length=64)


def _view(conv: Conversation) -> ConversationView:
    return ConversationView(
        id=conv.id,
        status=conv.status,
        customer_id=conv.customer_id,
        verified=conv.state.verified,
        pending_actions=[
            PendingActionView(action_id=a.id, tool=a.tool.value, summary=a.summary)
            for a in conv.state.pending_actions
            if a.status is PendingActionStatus.PROPOSED
        ],
    )


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(c: ContainerDep, principal: OptionalPrincipal) -> ConversationView:
    state = SessionState()
    customer_id = None
    if principal is not None and principal.role == "customer":
        customer_id = principal.customer_id
        state = SessionState(customer_id=customer_id, verified_via="demo_login")
    conv = await c.store.create_conversation(customer_id=customer_id, state=state)
    return _view(conv)


class EndChat(BaseModel):
    solved: bool


@router.post("/conversations/{conversation_id}/end")
async def end_conversation(
    conversation_id: ConversationId,
    body: EndChat,
    c: ContainerDep,
    handoff: HandoffDep,
    principal: OptionalPrincipal,
) -> ConversationView:
    """The customer ends the chat and answers "Did this solve your problem?"."""
    await owned_conversation(c, conversation_id, principal)
    await handoff.end_chat(conversation_id, solved=body.solved)
    return _view(await owned_conversation(c, conversation_id, principal))


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: ConversationId,
    c: ContainerDep,
    principal: OptionalPrincipal,
    after_id: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None,
) -> MessagesView:
    conv = await owned_conversation(c, conversation_id, principal)
    messages = await c.store.list_messages(conversation_id, after_id=after_id)
    return MessagesView(conversation=_view(conv), messages=messages)


async def sendable_conversation(
    conversation_id: ConversationId, request: Request, c: ContainerDep, principal: OptionalPrincipal
) -> Conversation:
    """Checks that must fail with a plain HTTP status run here: once an SSE stream has
    started, an exception inside the generator can no longer change the status code."""
    conv = await owned_conversation(c, conversation_id, principal)
    if conv.status is ConversationStatus.CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, "conversation is closed")
    lock = request.app.state.turn_locks.get(conversation_id)
    if conv.status is ConversationStatus.ACTIVE and lock is not None and lock.locked():
        raise HTTPException(status.HTTP_409_CONFLICT, "a reply is already in progress")
    return conv


SendableConversation = Annotated[Conversation, Depends(sendable_conversation)]


@router.post("/conversations/{conversation_id}/messages", response_class=EventSourceResponse)
async def post_message(
    conversation_id: ConversationId,
    body: PostMessage,
    request: Request,
    c: ContainerDep,
    conv: SendableConversation,
) -> AsyncIterable[ServerSentEvent]:
    if conv.status is not ConversationStatus.ACTIVE:
        stored = await c.store.add_message(conversation_id, Role.CUSTOMER, body.text)
        yield ServerSentEvent(
            event="forwarded", data={"message_id": stored.id, "status": conv.status.value}
        )
        return

    locks: dict[str, asyncio.Lock] = request.app.state.turn_locks
    lock = locks.setdefault(conversation_id, asyncio.Lock())
    async with lock:
        turn = TurnRequest(
            conversation_id=conversation_id,
            text=body.text,
            confirm_action_id=body.confirm_action_id,
            decline_action_id=body.decline_action_id,
        )
        async for event in c.runner.run_turn(turn):
            yield ServerSentEvent(event=event.type, data=event.model_dump(mode="json"))
