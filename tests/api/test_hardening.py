"""Agent identity, closed-conversation handoffs, input validation and the health endpoint."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.api.conftest import Api
from tests.api.test_inbox import escalated_conversation

A_UUID = "6f0f7a46-3c0a-4a4e-9a56-0d3a8f3c9b11"


async def test_demo_customers_carry_a_plain_scenario_description(api: Api) -> None:
    items = (await api.client.get("/api/auth/demo-customers")).json()
    assert len(items) == 16
    assert all(i["description"] for i in items)
    assert items[0]["scenario"] == "F01" and "refundable" in items[0]["description"]


async def test_agent_login_issues_a_random_agent_id_customers_get_none(api: Api) -> None:
    first = (await api.client.post("/api/auth/demo-login", json={"role": "agent"})).json()
    second = (await api.client.post("/api/auth/demo-login", json={"role": "agent"})).json()
    assert first["principal"]["agent_id"] and second["principal"]["agent_id"]
    assert first["principal"]["agent_id"] != second["principal"]["agent_id"]
    customer = (
        await api.client.post("/api/auth/demo-login", json={"role": "customer", "customer_id": 1})
    ).json()
    assert customer["principal"]["agent_id"] is None


async def test_same_display_name_is_not_the_same_agent(api: Api) -> None:
    alex = await api.agent("Alex Agent")
    impostor = await api.agent("Alex Agent")
    conversation_id = await escalated_conversation(api)
    claim = await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=alex)
    assert claim.json()["claimed_by_me"] is True

    taken = await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=impostor)
    assert taken.status_code == 409
    reply = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "hi"}, headers=impostor
    )
    assert reply.status_code == 409
    resolve = await api.client.post(f"/api/inbox/{conversation_id}/resolve", headers=impostor)
    assert resolve.status_code == 409

    mine = (await api.client.get("/api/inbox", headers=alex)).json()[0]
    theirs = (await api.client.get("/api/inbox", headers=impostor)).json()[0]
    assert mine["claimed_by_me"] is True and theirs["claimed_by_me"] is False
    assert mine["claimed_by"] == theirs["claimed_by"] == "Alex Agent"
    detail = (await api.client.get(f"/api/inbox/{conversation_id}", headers=impostor)).json()
    assert detail["item"]["claimed_by_me"] is False
    ok = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "hi"}, headers=alex
    )
    assert ok.status_code == 201


async def test_resolved_conversation_detail_is_readable_and_closed(api: Api) -> None:
    agent = await api.agent()
    conversation_id = await escalated_conversation(api)
    await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=agent)
    await api.client.post(f"/api/inbox/{conversation_id}/resolve", headers=agent)
    detail = (await api.client.get(f"/api/inbox/{conversation_id}", headers=agent)).json()
    assert detail["item"]["status"] == "closed"
    assert detail["item"]["escalation_status"] == "resolved"
    assert detail["item"]["claimed_by_me"] is True
    assert detail["messages"]


@pytest.mark.parametrize("claim_first", [False, True])
async def test_end_chat_closes_an_open_or_claimed_handoff(api: Api, claim_first: bool) -> None:
    agent = await api.agent()
    customer = await api.customer()
    conversation_id = await escalated_conversation(api, customer)
    if claim_first:
        await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=agent)

    ended = await api.client.post(
        f"/api/conversations/{conversation_id}/end", json={"solved": True}, headers=customer
    )
    assert ended.json()["status"] == "closed"

    async with api.engine.connect() as conn:
        row = (
            await conn.execute(
                text("select status, resolved_at from escalations where conversation_id = :c"),
                {"c": conversation_id},
            )
        ).one()
    # Closed by the customer, not resolved by a human: the outcome stays escalated.
    assert row.status == "closed" and row.resolved_at is not None
    assert (await api.client.get("/api/inbox", headers=agent)).json() == []
    detail = (await api.client.get(f"/api/inbox/{conversation_id}", headers=agent)).json()
    assert detail["item"]["status"] == "closed"
    assert detail["item"]["escalation_status"] == "closed"
    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert [r["outcome"] for r in rows if r["id"] == conversation_id] == ["escalated"]


async def test_human_reply_to_a_closed_conversation_is_409(api: Api) -> None:
    agent = await api.agent()
    customer = await api.customer()
    conversation_id = await escalated_conversation(api, customer)
    await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=agent)
    await api.client.post(
        f"/api/conversations/{conversation_id}/end", json={"solved": False}, headers=customer
    )
    reply = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "still there?"}, headers=agent
    )
    assert reply.status_code == 409
    assert reply.json()["detail"] == "conversation is closed"


# --- no 500s on odd input ---------------------------------------------------------


@pytest.mark.parametrize(
    "article_id", ["KB-1", "KB-0012", "kb-001", "KB-001%00", "x" * 5000, "..", "KB-999"]
)
async def test_odd_article_ids_are_404(api: Api, article_id: str) -> None:
    assert (await api.client.get(f"/api/help-center/articles/{article_id}")).status_code == 404


async def test_known_article_still_loads(api: Api) -> None:
    assert (await api.client.get("/api/help-center/articles/KB-007")).status_code == 200


@pytest.mark.parametrize("conversation_id", ["nope", "123", "x" * 3000, "%00", "6f0f7a46-3c0a"])
async def test_non_uuid_conversation_ids_are_404_everywhere(api: Api, conversation_id: str) -> None:
    agent = await api.agent()
    base = f"/api/conversations/{conversation_id}"
    assert (await api.client.get(f"{base}/messages")).status_code == 404
    assert (await api.client.post(f"{base}/end", json={"solved": True})).status_code == 404
    assert (await api.client.post(f"{base}/messages", json={"text": "hi"})).status_code == 404
    for method, path in [
        ("get", f"/api/inbox/{conversation_id}"),
        ("post", f"/api/inbox/{conversation_id}/claim"),
        ("post", f"/api/inbox/{conversation_id}/resolve"),
        ("get", f"/api/review/conversations/{conversation_id}"),
    ]:
        assert (await api.client.request(method, path, headers=agent)).status_code == 404, path
    reply = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "hi"}, headers=agent
    )
    assert reply.status_code == 404


async def test_unknown_but_well_formed_conversation_id_is_404(api: Api) -> None:
    assert (await api.client.get(f"/api/conversations/{A_UUID}/messages")).status_code == 404


@pytest.mark.parametrize("customer_id", [0, -1, 2_147_483_648, 10**30])
async def test_login_customer_id_is_bounded(api: Api, customer_id: int) -> None:
    r = await api.client.post(
        "/api/auth/demo-login", json={"role": "customer", "customer_id": customer_id}
    )
    assert r.status_code == 422


async def test_login_unknown_customer_is_404(api: Api) -> None:
    r = await api.client.post(
        "/api/auth/demo-login", json={"role": "customer", "customer_id": 2_147_483_647}
    )
    assert r.status_code == 404


@pytest.mark.parametrize("after_id", [-1, 2**63, 10**30])
async def test_after_id_is_bounded(api: Api, after_id: int) -> None:
    conversation_id = await api.new_conversation()
    r = await api.client.get(
        f"/api/conversations/{conversation_id}/messages", params={"after_id": after_id}
    )
    assert r.status_code == 422
    ok = await api.client.get(
        f"/api/conversations/{conversation_id}/messages", params={"after_id": 2**63 - 1}
    )
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "bad", ["", "   ", "\n\t ", "hello\x00world", "\x00", "bell\x07", "esc\x1b[31m", "a" * 4001]
)
async def test_bad_message_text_is_422_and_stores_nothing(api: Api, bad: str) -> None:
    conversation_id = await api.new_conversation()
    r = await api.client.post(f"/api/conversations/{conversation_id}/messages", json={"text": bad})
    assert r.status_code == 422
    listed = (await api.client.get(f"/api/conversations/{conversation_id}/messages")).json()
    assert listed["messages"] == []


async def test_message_text_is_stripped_and_keeps_newlines_and_tabs(api: Api) -> None:
    conversation_id = await api.new_conversation()
    await api.say(conversation_id, "  How long do I have\nto\treturn an item?  \n")
    listed = (await api.client.get(f"/api/conversations/{conversation_id}/messages")).json()
    assert listed["messages"][0]["text"] == "How long do I have\nto\treturn an item?"


async def test_agent_reply_text_is_validated_too(api: Api) -> None:
    agent = await api.agent()
    conversation_id = await escalated_conversation(api)
    await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=agent)
    for bad in ["", "  ", "a\x00b"]:
        r = await api.client.post(
            f"/api/inbox/{conversation_id}/reply", json={"text": bad}, headers=agent
        )
        assert r.status_code == 422


async def test_health_reports_provider_and_tracing(api: Api) -> None:
    body = (await api.client.get("/api/health")).json()
    assert body["status"] == "ok"
    assert body["llm"] == api.container.settings.llm_provider
    assert body["tracing"] is False


# --- second review: encodings, labels, ids ----------------------------------------------


async def test_lone_surrogate_is_422_not_500(api: Api) -> None:
    conversation_id = await api.new_conversation()
    raw = rb'{"text": "hi \ud800"}'
    r = await api.client.post(
        f"/api/conversations/{conversation_id}/messages",
        content=raw,
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422
    assert "input" not in r.text  # the 422 body never echoes what was sent
    login = await api.client.post(
        "/api/auth/demo-login",
        content=rb'{"role": "agent", "name": "Ev\ud800"}',
        headers={"content-type": "application/json"},
    )
    assert login.status_code == 422


@pytest.mark.parametrize("name", ["Ev\x00il", "two\nlines", "   ", "​"])
async def test_agent_display_name_is_a_clean_single_line(api: Api, name: str) -> None:
    r = await api.client.post("/api/auth/demo-login", json={"role": "agent", "name": name})
    assert r.status_code == 422


async def test_crlf_is_normalized_and_zero_width_only_text_is_rejected(api: Api) -> None:
    conversation_id = await api.new_conversation()
    ok = await api.client.post(
        f"/api/conversations/{conversation_id}/messages", json={"text": "line one\r\nline two"}
    )
    assert ok.status_code == 200
    blank = await api.client.post(
        f"/api/conversations/{conversation_id}/messages", json={"text": "​﻿"}
    )
    assert blank.status_code == 422


async def test_action_ids_are_bounded(api: Api) -> None:
    conversation_id = await api.new_conversation()
    r = await api.client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"text": "yes", "confirm_action_id": "a" * 65},
    )
    assert r.status_code == 422
