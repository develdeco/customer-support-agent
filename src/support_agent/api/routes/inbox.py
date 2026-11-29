"""Human handoff inbox (agent login only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from support_agent.api.auth import Principal, require_agent
from support_agent.api.deps import HandoffDep
from support_agent.api.validation import ConversationId, MessageText
from support_agent.contracts.conversations import StoredMessage
from support_agent.conversations.handoff import (
    ConflictError,
    InboxDetail,
    InboxItem,
    NotFoundError,
)

router = APIRouter(prefix="/api/inbox")

AgentDep = Annotated[Principal, Depends(require_agent)]


class AgentReply(BaseModel):
    text: MessageText = Field(min_length=1, max_length=4000)


def _agent_id(agent: Principal) -> str:
    if not agent.agent_id:  # a token issued before agent ids existed
        raise HTTPException(status.HTTP_403_FORBIDDEN, "log in again as a human agent")
    return agent.agent_id


def _http(exc: Exception) -> HTTPException:
    code = status.HTTP_404_NOT_FOUND if isinstance(exc, NotFoundError) else status.HTTP_409_CONFLICT
    return HTTPException(code, str(exc))


@router.get("")
async def list_inbox(handoff: HandoffDep, agent: AgentDep) -> list[InboxItem]:
    return await handoff.list_inbox(agent.agent_id)


@router.get("/{conversation_id}")
async def inbox_detail(
    conversation_id: ConversationId, handoff: HandoffDep, agent: AgentDep
) -> InboxDetail:
    try:
        return await handoff.get_detail(conversation_id, agent.agent_id)
    except NotFoundError as exc:
        raise _http(exc) from exc


@router.post("/{conversation_id}/claim")
async def claim(conversation_id: ConversationId, handoff: HandoffDep, agent: AgentDep) -> InboxItem:
    try:
        return await handoff.claim(conversation_id, _agent_id(agent), agent.name)
    except (NotFoundError, ConflictError) as exc:
        raise _http(exc) from exc


@router.post("/{conversation_id}/reply", status_code=status.HTTP_201_CREATED)
async def reply(
    conversation_id: ConversationId, body: AgentReply, handoff: HandoffDep, agent: AgentDep
) -> StoredMessage:
    try:
        return await handoff.reply(conversation_id, _agent_id(agent), agent.name, body.text)
    except (NotFoundError, ConflictError) as exc:
        raise _http(exc) from exc


@router.post("/{conversation_id}/resolve", status_code=status.HTTP_204_NO_CONTENT)
async def resolve(conversation_id: ConversationId, handoff: HandoffDep, agent: AgentDep) -> None:
    try:
        await handoff.resolve(conversation_id, _agent_id(agent), agent.name)
    except (NotFoundError, ConflictError) as exc:
        raise _http(exc) from exc
