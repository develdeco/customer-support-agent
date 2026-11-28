"""End-to-end happy path through the real API, graph, tools, retrieval and Postgres.

chat (SSE) -> route -> resolve -> search_help_center (hybrid retrieval) -> resolve -> cited answer.
Only the chat model is fake.
"""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.api.app import create_app
from support_agent.config import Settings
from support_agent.contracts.model import ModelCall
from support_agent.db.models import MessageRow, RetrievalRow, ToolCallRow, TurnRow
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.wiring import build_container
from tests.sse import post_sse

pytestmark = pytest.mark.integration


def policy_script(call: ModelCall) -> list[dict]:
    if call.purpose == "route":
        return [text_block(json.dumps({"intent": "policy_question", "wants_human": False}))]
    last = call.messages[-1]
    if (
        last["role"] == "user"
        and isinstance(last["content"], list)
        and any(b.get("type") == "tool_result" for b in last["content"])
    ):
        payload = json.loads(last["content"][0]["content"])
        ids = [r["article_id"] for r in payload["data"]["results"]]
        assert "KB-007" in ids, ids
        return [text_block("You can return most items within 30 days of delivery [KB-007].")]
    return [tool_use_block("toolu_1", "search_help_center", {"query": "return window"})]


async def test_policy_question_is_answered_with_citation(
    clean_conversations: AsyncEngine, settings: Settings
) -> None:
    model = FakeChatModel(script=policy_script)
    container = build_container(
        settings, model=model, embedder=HashEmbedder(384), engine=clean_conversations
    )
    app = create_app(container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        conv = (await client.post("/api/conversations")).json()
        events = await post_sse(
            client,
            f"/api/conversations/{conv['id']}/messages",
            {"text": "How long do I have to return an item?"},
        )

    names = [e for e, _ in events]
    assert names[0] == "tool_started"
    assert "tool_finished" in names and "text_delta" in names
    assert names[-1] == "done"
    done = events[-1][1]
    assert done["text"].startswith("You can return most items within 30 days")
    assert [c["article_id"] for c in done["citations"]] == ["KB-007"]
    assert done["intent"] == "policy_question"
    streamed = "".join(d["text"] for e, d in events if e == "text_delta")
    assert streamed == done["text"]

    # The router got only the latest message; the resolver saw the tool definitions.
    route_call, first_resolve = model.calls[0], model.calls[1]
    assert route_call.purpose == "route" and route_call.output_schema is not None
    assert {t["name"] for t in first_resolve.tools} >= {"search_help_center", "issue_refund"}

    async with clean_conversations.connect() as conn:
        roles = (await conn.execute(select(MessageRow.role).order_by(MessageRow.id))).scalars()
        assert list(roles) == ["customer", "assistant"]
        turn = (await conn.execute(select(TurnRow))).one()
        assert turn.intent == "policy_question"
        assert turn.transcript[0] == {
            "role": "user",
            "content": "How long do I have to return an item?",
        }
        assert turn.transcript[-1]["role"] == "assistant"
        tool_call = (await conn.execute(select(ToolCallRow))).one()
        assert tool_call.name == "search_help_center" and tool_call.status == "ok"
        retrieval = (await conn.execute(select(RetrievalRow))).one()
        assert retrieval.tool_use_id == "toolu_1"
        assert "KB-007" in [r["article_id"] for r in retrieval.results]
