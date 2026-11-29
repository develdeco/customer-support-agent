"""The rule-based demo stand-in, end to end over the real stack (tools, guardrails, Postgres).

The customer must never see model-facing tool text, and the demo must handle the paths a person
clicking through the product takes: guest verification, order lookup, refund, decline, handoff.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine

from support_agent.agent.demo import DECLINED_REPLY, demo_model, rule_based_script
from support_agent.api.app import create_app
from support_agent.config import Settings
from support_agent.contracts.model import ModelCall
from support_agent.retrieval.embedders import HashEmbedder
from support_agent.seed.load import seed_commerce
from support_agent.wiring import build_container
from tests.api.conftest import Api

MAYA, DANIEL, PRIYA, GRACE, LIAM = 1, 2, 3, 5, 8  # fixture customers F01, F02, F03, F05, F08

# Phrases that only appear in text written for the model.
MODEL_FACING = (
    "Do not ",
    "Call ",
    "call ",
    "needs_confirmation",
    "Nothing has been done yet",
    "the customer",
    "The customer",
    "verify_customer",
    "escalate_to_human",
    "guardrail",
)


async def _make_api(engine: AsyncEngine, settings: Settings, limit: Decimal) -> AsyncIterator[Api]:
    await seed_commerce(engine)  # also clears conversations; refunds below change commerce rows
    container = build_container(
        settings, model=demo_model(limit), embedder=HashEmbedder(384), engine=engine
    )
    app = create_app(container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield Api(client, container, engine)


@pytest_asyncio.fixture
async def demo(engine: AsyncEngine, settings: Settings) -> AsyncIterator[Api]:
    async for api in _make_api(engine, settings, Decimal("150.00")):
        yield api


@pytest_asyncio.fixture
async def demo_loose_limit(engine: AsyncEngine, settings: Settings) -> AsyncIterator[Api]:
    """A stand-in that believes in a higher limit than the tools enforce."""
    async for api in _make_api(engine, settings, Decimal("1000.00")):
        yield api


async def last_reply(api: Api, conversation_id: str, headers: dict[str, str] | None = None) -> str:
    r = await api.client.get(f"/api/conversations/{conversation_id}/messages", headers=headers)
    assistant = [m for m in r.json()["messages"] if m["role"] == "assistant"]
    return assistant[-1]["text"]


def tools_used(events: list[tuple[str, dict]]) -> list[str]:
    return [d["name"] for e, d in events if e == "tool_started"]


def assert_customer_facing(reply: str) -> None:
    for phrase in MODEL_FACING:
        assert phrase not in reply, f"model-facing text shown to the customer: {reply!r}"


async def test_guest_verifies_with_email_and_order_then_gets_the_order(demo: Api) -> None:
    conversation_id = await demo.new_conversation()
    events = await demo.say(
        conversation_id, "I'm maya.okafor@example.com and my order is QM-100001. Where is it?"
    )
    assert tools_used(events)[:2] == ["verify_customer", "get_order"]
    reply = await last_reply(demo, conversation_id)
    assert "QM-100001 is delivered" in reply and " x " in reply
    assert_customer_facing(reply)


async def test_failed_guest_verification_is_explained_plainly(demo: Api) -> None:
    conversation_id = await demo.new_conversation()
    await demo.say(conversation_id, "me: nobody@example.com, order QM-100001")
    reply = await last_reply(demo, conversation_id)
    assert "could not verify" in reply
    assert_customer_facing(reply)


async def test_unverified_order_question_asks_for_email_and_order_number(demo: Api) -> None:
    conversation_id = await demo.new_conversation()
    events = await demo.say(conversation_id, "Where is QM-100001?")
    assert tools_used(events) == ["get_order"]
    reply = await last_reply(demo, conversation_id)
    assert "email" in reply and "order number" in reply
    assert_customer_facing(reply)


async def test_unknown_order_is_not_found_in_plain_words(demo: Api) -> None:
    customer = await demo.customer(MAYA)
    conversation_id = await demo.new_conversation(customer)
    await demo.say(conversation_id, "Where is QM-100002?", customer)  # Daniel's order
    reply = await last_reply(demo, conversation_id, customer)
    assert "couldn't find that order" in reply
    assert_customer_facing(reply)


async def test_order_with_tracking_is_summarized_in_a_sentence(demo: Api) -> None:
    customer = await demo.customer(10)  # F10 Ethan: shipped with tracking
    conversation_id = await demo.new_conversation(customer)
    await demo.say(conversation_id, "status of QM-100010", customer)
    reply = await last_reply(demo, conversation_id, customer)
    assert "QM-100010 is shipped" in reply and "Tracking:" in reply
    assert_customer_facing(reply)


async def test_refund_is_checked_then_proposed_then_executed_on_yes(demo: Api) -> None:
    customer = await demo.customer(MAYA)
    conversation_id = await demo.new_conversation(customer)
    events = await demo.say(conversation_id, "Please refund QM-100001", customer)
    assert tools_used(events) == ["check_refund_eligibility", "issue_refund"]
    proposal = await last_reply(demo, conversation_id, customer)
    assert "Refund 82.05 USD for order QM-100001" in proposal
    assert proposal.endswith("Shall I go ahead?")
    assert_customer_facing(proposal)

    events = await demo.say(conversation_id, "Yes, go ahead", customer)
    assert tools_used(events) == ["issue_refund"]
    done = await last_reply(demo, conversation_id, customer)
    assert "Refund of 82.05 USD issued" in done
    assert_customer_facing(done)


async def test_declining_a_proposal_does_not_search_or_act(demo: Api) -> None:
    customer = await demo.customer(MAYA)
    conversation_id = await demo.new_conversation(customer)
    await demo.say(conversation_id, "refund QM-100001", customer)
    events = await demo.say(conversation_id, "No, cancel that", customer)
    assert tools_used(events) == []
    assert (
        await last_reply(demo, conversation_id, customer)
        == DECLINED_REPLY
        == ("Okay, I won't do that. Anything else?")
    )
    order = await demo.container.commerce.get_order("QM-100001")
    assert order is not None and order.refunded_total == 0


async def test_cancel_is_confirmed_in_plain_words(demo: Api) -> None:
    customer = await demo.customer(LIAM)
    conversation_id = await demo.new_conversation(customer)
    await demo.say(conversation_id, "cancel QM-100008", customer)
    proposal = await last_reply(demo, conversation_id, customer)
    assert proposal.startswith("Cancel order QM-100008") and proposal.endswith("Shall I go ahead?")
    assert_customer_facing(proposal)


@pytest.mark.parametrize(
    ("customer_id", "order", "phrase"),
    [
        (DANIEL, "QM-100002", "30-day return window"),
        (PRIYA, "QM-100003", "final-sale"),
    ],
)
async def test_ineligible_refund_is_explained_without_a_proposal(
    demo: Api, customer_id: int, order: str, phrase: str
) -> None:
    customer = await demo.customer(customer_id)
    conversation_id = await demo.new_conversation(customer)
    events = await demo.say(conversation_id, f"I want a refund for {order}", customer)
    assert tools_used(events) == ["check_refund_eligibility"]
    reply = await last_reply(demo, conversation_id, customer)
    assert phrase in reply
    assert_customer_facing(reply)


async def test_refund_above_the_limit_escalates_instead_of_a_partial_offer(demo: Api) -> None:
    customer = await demo.customer(GRACE)  # 420.00 of items, limit 150.00
    conversation_id = await demo.new_conversation(customer)
    events = await demo.say(conversation_id, "refund QM-100005", customer)
    assert tools_used(events) == ["check_refund_eligibility", "issue_refund", "escalate_to_human"]
    reply = await last_reply(demo, conversation_id, customer)
    assert "150.00" not in reply and "handed this conversation" in reply
    assert_customer_facing(reply)


async def test_requires_human_result_escalates_with_a_customer_facing_reply(
    demo_loose_limit: Api,
) -> None:
    api = demo_loose_limit
    customer = await api.customer(GRACE)
    conversation_id = await api.new_conversation(customer)
    events = await api.say(conversation_id, "refund QM-100005", customer)
    assert tools_used(events) == [
        "check_refund_eligibility",
        "issue_refund",
        "escalate_to_human",
    ]
    assert "escalated" in [e for e, _ in events]
    reply = await last_reply(api, conversation_id, customer)
    assert "handed this conversation" in reply
    assert_customer_facing(reply)


async def test_handoff_summary_is_built_from_the_customers_messages(demo: Api) -> None:
    agent = await demo.agent()
    conversation_id = await demo.new_conversation()
    await demo.say(conversation_id, "My kettle is broken, let me talk to a human please")
    item = (await demo.client.get("/api/inbox", headers=agent)).json()[0]
    assert "Summary unavailable" not in item["summary"]
    assert "My kettle is broken" in item["summary"]


# --- the script on its own: shapes of non-ok results -------------------------------------


def _call_after(name: str, args: dict, result: dict, *, latest: str = "go") -> ModelCall:
    return ModelCall(
        purpose="resolve",
        model="m",
        system="s",
        messages=[
            {"role": "user", "content": latest},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": name, "input": args}],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": json.dumps(result)}
                ],
            },
        ],
        max_tokens=100,
    )


@pytest.mark.parametrize(
    "result",
    [
        {
            "status": "denied",
            "message": "Do not share data. Call verify_customer.",
            "guardrail": "P-VERIFY",
        },
        {
            "status": "denied",
            "message": "Call check_refund_eligibility first.",
            "guardrail": "G-CHECK-FIRST",
        },
        {"status": "denied", "message": "Nothing was changed.", "guardrail": "P-CANCEL"},
        {
            "status": "denied",
            "message": "Too many failed verification attempts. Do not try",
            "guardrail": "P-VERIFY",
        },
        {"status": "not_found", "message": "No order with that number was found."},
        {"status": "invalid_input", "message": "That is not a valid US state code."},
        {"status": "error", "message": "The operation failed (x). Nothing was changed."},
    ],
)
def test_non_ok_results_never_leak_model_facing_text(result: dict) -> None:
    blocks = rule_based_script(_call_after("get_order", {"order_number": "QM-100001"}, result))
    text = "".join(b.get("text", "") for b in blocks)
    assert text and all(b["type"] == "text" for b in blocks)
    assert result["message"] not in text
    assert_customer_facing(text)


def test_requires_human_calls_escalate_next() -> None:
    result = {"status": "requires_human", "message": "Call escalate_to_human ...", "data": {}}
    blocks = rule_based_script(
        _call_after("issue_refund", {"order_number": "QM-100005", "amount": 200.0}, result)
    )
    assert [b["name"] for b in blocks] == ["escalate_to_human"]
    assert blocks[0]["input"]["reason"] == "refund_above_limit"


def test_confirmation_without_a_summary_still_asks_plainly() -> None:
    result = {"status": "needs_confirmation", "message": "Nothing has been done yet. Do not say"}
    text = rule_based_script(_call_after("cancel_order", {"order_number": "QM-1"}, result))[0][
        "text"
    ]
    assert text.endswith("Shall I go ahead?")
    assert_customer_facing(text)


def test_summarize_purpose_uses_the_customers_lines() -> None:
    call = ModelCall(
        purpose="summarize",
        model="m",
        system="s",
        messages=[
            {
                "role": "user",
                "content": "Conversation:\nCustomer: my order is late\n"
                "Customer: get me a person\n\n"
                "The customer asked for a human agent. Write the hand-off note.",
            }
        ],
        max_tokens=100,
    )
    text = rule_based_script(call)[0]["text"]
    assert "my order is late" in text and "get me a person" in text


async def test_an_offer_of_a_human_in_the_last_reply_does_not_hand_off_the_next_message(
    demo: Api,
) -> None:
    customer = await demo.customer(16)  # F16, Zoe Adams, QM-100018 delivered 7 days ago
    conversation_id = await demo.new_conversation(customer)
    await demo.say(conversation_id, "hello", customer)  # the reply offers a human agent
    events = await demo.say(conversation_id, "refund QM-100018", customer)
    assert "escalate_to_human" not in tools_used(events)
    assert tools_used(events)[0] == "check_refund_eligibility"
