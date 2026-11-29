"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from support_agent.api.auth import Principal, optional_principal
from support_agent.contracts.conversations import Conversation
from support_agent.conversations.handoff import HandoffService
from support_agent.conversations.review import ReviewService
from support_agent.wiring import Container

OptionalPrincipal = Annotated[Principal | None, Depends(optional_principal)]


def container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(container)]


def handoff_service(c: ContainerDep) -> HandoffService:
    return HandoffService(c.sessions, c.store)


def review_service(c: ContainerDep) -> ReviewService:
    return ReviewService(c.sessions, c.store, c.tracer.trace_url)


HandoffDep = Annotated[HandoffService, Depends(handoff_service)]
ReviewDep = Annotated[ReviewService, Depends(review_service)]


async def owned_conversation(
    c: Container, conversation_id: str, principal: Principal | None
) -> Conversation:
    conv = await c.store.get_conversation(conversation_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    if principal is not None and principal.role == "agent":
        return conv
    # Demo-login conversations belong to that customer. Anonymous conversations (verified by
    # email + order number, or not at all) are reachable through their unguessable id only.
    if conv.state.verified_via == "demo_login" and (
        principal is None or principal.customer_id != conv.customer_id
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not your conversation")
    return conv
