"""Review list and detail, the help-center article endpoint and the demo customer list."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import text

from tests.api.conftest import Api


async def test_review_list_and_detail(api: Api) -> None:
    agent = await api.agent()
    conversation_id = await api.new_conversation(await api.customer())
    headers = await api.customer()
    await api.say(conversation_id, "How long do I have to return an item?", headers)
    await api.say(conversation_id, "And what about gift cards?", headers)
    async with api.engine.begin() as conn:
        await conn.execute(text("update turns set cost_usd = 0.0123"))

    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == conversation_id
    assert row["customer_name"] == "Maya Okafor"
    assert row["turn_count"] == 2 and row["tool_call_count"] == 2
    assert len(row["source_article_ids"]) >= 1
    assert all(a.startswith("KB-") for a in row["source_article_ids"])
    assert Decimal(row["total_cost_usd"]) == Decimal("0.0246")
    assert row["latency_p50_ms"] is not None and row["latency_max_ms"] >= row["latency_p50_ms"]
    assert row["outcome"] == "open" and row["trace_url"] is None  # NoopTracer: no link

    detail = (
        await api.client.get(f"/api/review/conversations/{conversation_id}", headers=agent)
    ).json()
    assert detail["conversation"]["id"] == conversation_id
    turn = detail["turns"][0]
    assert turn["index"] == 0
    assert turn["customer_message"] == "How long do I have to return an item?"
    assert turn["intent"] == "policy_question"
    assert turn["assistant_reply"].startswith("Here is what the help center says")
    call = turn["tool_calls"][0]
    assert call["name"] == "search_help_center" and call["status"] == "ok"
    assert call["arguments"] == {"query": "return window"} and call["attempts"] == 1
    retrieval = turn["retrievals"][0]
    assert retrieval["results"] and {"article_id", "rank", "score"} <= set(retrieval["results"][0])
    assert turn["usage_by_model"] and turn["latency_ms"] > 0
    assert Decimal(turn["cost_usd"]) == Decimal("0.0123")
    assert turn["citations"] and turn["guard_violations"] == []
    assert len(detail["messages"]) == 4


async def test_cost_is_unknown_when_any_turn_has_no_price(api: Api) -> None:
    agent = await api.agent()
    conversation_id = await api.new_conversation()
    await api.say(conversation_id, "How long do I have to return an item?")
    await api.say(conversation_id, "And gift cards?")
    async with api.engine.begin() as conn:
        await conn.execute(text("update turns set cost_usd = null where turn_index = 1"))
    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert rows[0]["total_cost_usd"] is None


async def test_review_filter_by_outcome(api: Api) -> None:
    agent = await api.agent()
    await api.say(await api.new_conversation(), "How long do I have to return an item?")
    await api.say(await api.new_conversation(), "I want a human")
    by_outcome = {}
    for outcome in ("open", "escalated", "resolved", "abandoned"):
        r = await api.client.get(
            "/api/review/conversations", params={"outcome": outcome}, headers=agent
        )
        by_outcome[outcome] = len(r.json())
    assert by_outcome == {"open": 1, "escalated": 1, "resolved": 0, "abandoned": 0}
    bad = await api.client.get(
        "/api/review/conversations", params={"outcome": "bogus"}, headers=agent
    )
    assert bad.status_code == 422


async def test_help_center_article(api: Api) -> None:
    r = await api.client.get("/api/help-center/articles/KB-007")
    assert r.status_code == 200
    article = r.json()
    assert article["id"] == "KB-007" and article["title"] and article["category"]
    assert article["updated_at"].count("-") == 2 and len(article["body"]) > 50
    assert (await api.client.get("/api/help-center/articles/KB-999")).status_code == 404


async def test_demo_customers_list_fixture_scenarios(api: Api) -> None:
    customers = (await api.client.get("/api/auth/demo-customers")).json()
    assert customers[0]["scenario"] == "F01" and customers[0]["id"] == 1
    assert len(customers) == 16
