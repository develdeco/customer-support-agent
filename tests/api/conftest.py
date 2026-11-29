"""Fixtures for the API tests: a real app over Postgres with a scripted fake chat model."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.api.app import create_app
from support_agent.config import Settings
from support_agent.contracts.model import ContentBlock, ModelCall
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.wiring import Container, build_container
from tests.sse import post_sse

MAYA = 1  # fixture customer F01
DANIEL = 2  # fixture customer F02


def _latest_text(call: ModelCall) -> str:
    for m in reversed(call.messages):
        if m["role"] == "user" and isinstance(m["content"], str):
            return m["content"]
    return ""


def script(call: ModelCall) -> list[ContentBlock]:
    text = _latest_text(call).lower()
    if call.purpose == "route":
        wants = "human" in text
        intent = "human_handoff" if wants else "policy_question"
        return [text_block(json.dumps({"intent": intent, "wants_human": wants}))]
    if call.purpose == "summarize":  # the router's handoff path writes the summary
        return [text_block("Customer asked for a human agent.")]
    last = call.messages[-1]
    if last["role"] == "user" and isinstance(last["content"], list):
        block = last["content"][0]
        if block.get("type") == "tool_result":
            payload = json.loads(block["content"])
            if "escalation_id" in payload.get("data", {}):
                return [text_block("I have passed this to a human agent.")]
            ids = [r["article_id"] for r in payload["data"].get("results", [])]
            cite = f" [{ids[0]}]" if ids else ""
            return [text_block(f"Here is what the help center says{cite}.")]
    if "human" in text:
        return [
            tool_use_block(
                "toolu_h",
                "escalate_to_human",
                {
                    "reason": "customer_requested_human",
                    "summary": "Customer asked for a human agent.",
                    "priority": "normal",
                },
            )
        ]
    return [tool_use_block("toolu_1", "search_help_center", {"query": "return window"})]


@dataclass
class Api:
    client: httpx.AsyncClient
    container: Container
    engine: AsyncEngine

    async def login(self, role: str, **kwargs: object) -> dict[str, str]:
        r = await self.client.post("/api/auth/demo-login", json={"role": role, **kwargs})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}

    async def customer(self, customer_id: int = MAYA) -> dict[str, str]:
        return await self.login("customer", customer_id=customer_id)

    async def agent(self, name: str = "Alex Agent") -> dict[str, str]:
        return await self.login("agent", name=name)

    async def new_conversation(self, headers: dict[str, str] | None = None) -> str:
        r = await self.client.post("/api/conversations", headers=headers or {})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    async def say(
        self, conversation_id: str, text: str, headers: dict[str, str] | None = None
    ) -> list[tuple[str, dict]]:
        return await post_sse(
            self.client,
            f"/api/conversations/{conversation_id}/messages",
            {"text": text},
            headers,
        )


@pytest_asyncio.fixture
async def api(clean_conversations: AsyncEngine, settings: Settings) -> AsyncIterator[Api]:
    container = build_container(
        settings,
        model=FakeChatModel(script=script),
        embedder=HashEmbedder(384),
        engine=clean_conversations,
    )
    app = create_app(container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Api(client, container, clean_conversations)
