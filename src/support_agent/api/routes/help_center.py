"""Help-center article reader (citations in the chat link here)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from support_agent.api.deps import ContainerDep
from support_agent.api.validation import ARTICLE_ID_RE
from support_agent.db.models import ArticleRow

router = APIRouter(prefix="/api/help-center")


class ArticleView(BaseModel):
    id: str
    title: str
    category: str
    updated_at: date
    body: str


@router.get("/articles/{article_id}")
async def get_article(article_id: str, c: ContainerDep) -> ArticleView:
    if not ARTICLE_ID_RE.match(article_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "article not found")
    async with c.sessions() as session:
        row = await session.get(ArticleRow, article_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "article not found")
    return ArticleView(
        id=row.id,
        title=row.title,
        category=row.category,
        updated_at=row.updated_at,
        body=row.body,
    )
