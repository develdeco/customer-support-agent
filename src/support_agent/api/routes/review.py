"""Conversation review (agent login only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from support_agent.api.auth import Principal, require_agent
from support_agent.api.deps import ReviewDep
from support_agent.api.validation import ConversationId
from support_agent.contracts.conversations import Outcome
from support_agent.conversations.handoff import NotFoundError
from support_agent.conversations.review import ReviewDetail, ReviewRow

router = APIRouter(prefix="/api/review")

AgentDep = Annotated[Principal, Depends(require_agent)]


@router.get("/conversations")
async def list_conversations(
    review: ReviewDep, agent: AgentDep, outcome: Outcome | None = None
) -> list[ReviewRow]:
    return await review.list_conversations(outcome=outcome)


@router.get("/conversations/{conversation_id}")
async def conversation_detail(
    conversation_id: ConversationId, review: ReviewDep, agent: AgentDep
) -> ReviewDetail:
    try:
        return await review.get_detail(conversation_id)
    except NotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
