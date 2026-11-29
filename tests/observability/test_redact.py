from __future__ import annotations

import pytest

from support_agent.observability.redact import redact, redact_obj
from support_agent.seed.fixtures import FIXTURES


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("mail me at maya.okafor@example.com please", "maya.okafor@example.com"),
        ("a+tag@sub.example.org", "a+tag@sub.example.org"),
        ("I live at 214 Alder Street, Portland, OR 97205", "214 Alder"),
        ("ship to 88 Birchwood Lane", "Birchwood"),
        ("send it to 1200 Prairie Avenue apt 4", "Prairie"),
        ("123 N. Main St", "Main St"),
        ("42 Oak Ave, Apt 5B", "Oak Ave"),
        ("my place is 9 summit ridge", "summit ridge"),
        ("P.O. Box 4411", "4411"),
        ("card 4242 4242 4242 4242 expired", "4242 4242"),
        ("4242-4242-4242-4242", "4242-4242"),
        ("4242424242424242", "4242424242424242"),
        ("amex 3782 822463 10005", "822463"),
        ("my card ending in 4242", "4242"),
        ("Visa card ending 1234 was charged", "1234"),
        ("the last 4 digits are 9876", "9876"),
        ("CVV 123", "123"),
        ("cvc: 4567", "4567"),
        ("the security code is 321", "321"),
        ("call 503-555-0142 now", "555-0142"),
        ("(503) 555-0142", "555-0142"),
        ("+1 503 555 0142", "555 0142"),
        ("5035550142", "5035550142"),
        ("503.555.0142", "555.0142"),
    ],
)
def test_redacts(text: str, gone: str) -> None:
    out = redact(text)
    assert gone not in out
    assert "[" in out


@pytest.mark.parametrize(
    "text",
    [
        "Order QM-100001 is delivered",
        "see KB-012 for the policy",
        "SKU QM-HOM-002 and QM-KIT-004",
        "refund of $1,299.00 approved",
        "total 149.95 USD",
        "delivered on 2026-11-28",
        "2026-11-28T10:15:30Z",
        "ordered 10 days ago",
        "I need 3 items by Friday",
        "ending in 5 days",
        "the sale is ending soon",
        "2 days on the road",
        "limit is 1500",
        "trace 4bf92f3577b34da6a3ce929d0e0e4736",
        "No PII here at all.",
        "",
    ],
)
def test_leaves_intact(text: str) -> None:
    assert redact(text) == text


def test_idempotent() -> None:
    text = "maya@example.com 214 Alder Street card 4242 4242 4242 4242 ending in 4242 cvv 123"
    once = redact(text)
    assert redact(once) == once


def test_mixed_message_keeps_business_ids() -> None:
    out = redact("Order QM-100001 for maya@example.com costs $49.00, card ending 4242, KB-012")
    assert out == "Order QM-100001 for [EMAIL] costs $49.00, [CARD_LAST4], KB-012"


def test_every_fixture_address_and_email_redacted() -> None:
    for c in FIXTURES:
        out = redact(f"{c.email} lives at {c.address.line1}, {c.address.city}")
        assert c.email not in out
        assert c.address.line1 not in out


def test_redact_obj_recurses() -> None:
    obj = {
        "a": ["x@example.com", {"b": ("4242 4242 4242 4242", 3)}],
        "n": 5,
        "ok": "QM-100001",
        "none": None,
    }
    out = redact_obj(obj)
    assert out == {"a": ["[EMAIL]", {"b": ["[CARD]", 3]}], "n": 5, "ok": "QM-100001", "none": None}


def test_redact_obj_pydantic() -> None:
    from support_agent.contracts.model import Usage

    assert redact_obj(Usage(input_tokens=3))["input_tokens"] == 3


def test_percent_encoded_emails_in_logged_urls_are_redacted() -> None:
    from support_agent.observability.redact import redact

    line = 'GET /api/review?who=daniel.reyes%40example.net HTTP/1.1" 200'
    assert "daniel.reyes" not in redact(line)
