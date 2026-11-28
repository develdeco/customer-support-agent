"""Customer chat: demo login, conversations, streaming turns (SSE), polling for human replies."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from support_agent.api.auth import Principal, issue_token
from support_agent.api.deps import ContainerDep, HandoffDep, OptionalPrincipal, owned_conversation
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
    customer_id: int | None = None
    name: str | None = Field(default=None, max_length=60)


class LoginResult(BaseModel):
    token: str
    principal: Principal


class DemoCustomer(BaseModel):
    id: int
    name: str
    email: str
    scenario: str


@router.get("/auth/demo-customers")
async def demo_customers() -> list[DemoCustomer]:
    return [
        DemoCustomer(id=i, name=fx.name, email=fx.email, scenario=fx.key)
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
        principal = Principal(role="agent", name=body.name or "Support Agent")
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
    text: str = Field(min_length=1, max_length=4000)
    confirm_action_id: str | None = None
    decline_action_id: str | None = None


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
    conversation_id: str,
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
    conversation_id: str,
    c: ContainerDep,
    principal: OptionalPrincipal,
    after_id: int | None = None,
) -> MessagesView:
    conv = await owned_conversation(c, conversation_id, principal)
    messages = await c.store.list_messages(conversation_id, after_id=after_id)
    return MessagesView(conversation=_view(conv), messages=messages)


async def sendable_conversation(
    conversation_id: str, request: Request, c: ContainerDep, principal: OptionalPrincipal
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
    conversation_id: str,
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
