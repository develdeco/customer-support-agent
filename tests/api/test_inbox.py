"""Human handoff inbox: escalate, claim, reply, resolve, and who may do what."""

from __future__ import annotations

from sqlalchemy import text

from tests.api.conftest import DANIEL, Api


async def escalated_conversation(api: Api, headers: dict[str, str] | None = None) -> str:
    conversation_id = await api.new_conversation(headers)
    events = await api.say(conversation_id, "Please let me talk to a human", headers)
    assert "escalated" in [e for e, _ in events]
    return conversation_id


async def test_full_handoff_flow(api: Api) -> None:
    customer = await api.customer()
    agent = await api.agent("Alex Agent")
    conversation_id = await escalated_conversation(api, customer)

    items = (await api.client.get("/api/inbox", headers=agent)).json()
    assert len(items) == 1
    item = items[0]
    assert item["conversation_id"] == conversation_id
    assert item["status"] == "awaiting_human"
    assert item["reason"] == "customer_requested_human"
    assert item["priority"] == "normal"
    assert item["summary"] == "Customer asked for a human agent."
    assert item["customer_name"] == "Maya Okafor"
    assert item["waiting_seconds"] >= 0

    # A customer message while waiting is forwarded, not answered by the assistant.
    events = await api.say(conversation_id, "Are you there?", customer)
    assert [e for e, _ in events] == ["forwarded"]

    claimed = await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=agent)
    assert claimed.status_code == 200
    assert claimed.json()["status"] == "human_active"
    assert claimed.json()["claimed_by"] == "Alex Agent"

    detail = (await api.client.get(f"/api/inbox/{conversation_id}", headers=agent)).json()
    roles = [m["role"] for m in detail["messages"]]
    assert roles[:2] == ["customer", "assistant"]
    assert "system" in roles and "customer" in roles[2:]

    last_id = detail["messages"][-1]["id"]
    reply = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "Hi Maya, I can help."}, headers=agent
    )
    assert reply.status_code == 201
    assert reply.json()["role"] == "human_agent" and reply.json()["author"] == "Alex Agent"

    polled = (
        await api.client.get(
            f"/api/conversations/{conversation_id}/messages",
            params={"after_id": last_id},
            headers=customer,
        )
    ).json()
    assert polled["conversation"]["status"] == "human_active"
    assert [(m["role"], m["text"]) for m in polled["messages"]] == [
        ("human_agent", "Hi Maya, I can help.")
    ]

    resolved = await api.client.post(f"/api/inbox/{conversation_id}/resolve", headers=agent)
    assert resolved.status_code == 204
    assert (await api.client.get("/api/inbox", headers=agent)).json() == []
    after = (
        await api.client.get(f"/api/conversations/{conversation_id}/messages", headers=customer)
    ).json()
    assert after["conversation"]["status"] == "closed"
    rows = (await api.client.get("/api/review/conversations", headers=agent)).json()
    assert rows[0]["outcome"] == "resolved" and rows[0]["escalated"] is True


async def test_cannot_reply_before_claiming_or_after_another_agent_claimed(api: Api) -> None:
    alex = await api.agent("Alex Agent")
    sam = await api.agent("Sam Support")
    conversation_id = await escalated_conversation(api)

    early = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "hello"}, headers=alex
    )
    assert early.status_code == 409

    assert (await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=alex)).is_success
    # Claiming again as the same agent is fine; another agent is refused.
    assert (await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=alex)).is_success
    taken = await api.client.post(f"/api/inbox/{conversation_id}/claim", headers=sam)
    assert taken.status_code == 409
    stolen = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "mine"}, headers=sam
    )
    assert stolen.status_code == 409


async def test_inbox_orders_high_priority_first_and_skips_unescalated(api: Api) -> None:
    agent = await api.agent()
    await api.say(await api.new_conversation(), "How long do I have to return an item?")
    first = await escalated_conversation(api)
    second = await escalated_conversation(api)
    async with api.engine.begin() as conn:
        await conn.execute(
            text("update escalations set priority='high' where conversation_id = :c"),
            {"c": second},
        )
    items = (await api.client.get("/api/inbox", headers=agent)).json()
    assert [i["conversation_id"] for i in items] == [second, first]


async def test_inbox_and_review_require_the_agent_principal(api: Api) -> None:
    customer = await api.customer()
    conversation_id = await escalated_conversation(api, customer)
    paths = [
        ("get", "/api/inbox"),
        ("get", f"/api/inbox/{conversation_id}"),
        ("post", f"/api/inbox/{conversation_id}/claim"),
        ("post", f"/api/inbox/{conversation_id}/resolve"),
        ("get", "/api/review/conversations"),
        ("get", f"/api/review/conversations/{conversation_id}"),
    ]
    for method, path in paths:
        anonymous = await api.client.request(method, path)
        as_customer = await api.client.request(method, path, headers=customer)
        assert anonymous.status_code == 403, path
        assert as_customer.status_code == 403, path
    reply = await api.client.post(
        f"/api/inbox/{conversation_id}/reply", json={"text": "hi"}, headers=customer
    )
    assert reply.status_code == 403


async def test_unknown_conversation_is_404_for_agents(api: Api) -> None:
    agent = await api.agent()
    assert (await api.client.get("/api/inbox/nope", headers=agent)).status_code == 404
    assert (await api.client.post("/api/inbox/nope/claim", headers=agent)).status_code == 404
    assert (
        await api.client.get("/api/review/conversations/nope", headers=agent)
    ).status_code == 404


async def test_another_demo_customer_cannot_read_or_end_a_conversation(api: Api) -> None:
    maya = await api.customer()
    daniel = await api.customer(DANIEL)
    conversation_id = await api.new_conversation(maya)
    path = f"/api/conversations/{conversation_id}"
    assert (await api.client.get(f"{path}/messages", headers=daniel)).status_code == 403
    assert (await api.client.get(f"{path}/messages")).status_code == 403
    ended = await api.client.post(f"{path}/end", json={"solved": True}, headers=daniel)
    assert ended.status_code == 403
    assert (await api.client.get(f"{path}/messages", headers=maya)).status_code == 200
