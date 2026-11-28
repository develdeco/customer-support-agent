"""TurnGuard unit tests: no Docker, no network."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from support_agent.contracts.tools import (
    PendingAction,
    PendingActionStatus,
    SessionState,
    ToolCallRecord,
    ToolName,
    ToolResult,
    ToolStatus,
)
from support_agent.guardrails.factory import build_guard
from support_agent.guardrails.turn_guard import BasicTurnGuard, classify_reply

NOW = datetime(2026, 11, 28, tzinfo=UTC)
guard = BasicTurnGuard()


def action(
    id_: str = "act_1",
    tool: ToolName = ToolName.ISSUE_REFUND,
    order: str = "QM-100001",
    after: int = 1,
    status: PendingActionStatus = PendingActionStatus.PROPOSED,
) -> PendingAction:
    return PendingAction(
        id=id_,
        tool=tool,
        arguments={"order_number": order, "amount": "20.00"},
        summary=f"Do {tool.value} on {order}.",
        status=status,
        proposed_at=NOW,
        proposed_after_message_id=after,
    )


def state_with(*actions: PendingAction) -> SessionState:
    return SessionState(customer_id=1, verified_via="email_order", pending_actions=list(actions))


def say(state: SessionState, text: str, message_id: int = 2, **buttons: str) -> list[str]:
    update = guard.on_user_message(
        state,
        text=text,
        message_id=message_id,
        confirm_action_id=buttons.get("confirm"),
        decline_action_id=buttons.get("decline"),
    )
    return update.confirmed + [f"declined:{d}" for d in update.declined]


@pytest.mark.parametrize(
    "text",
    [
        "yes",
        "Yes!",
        "yes please",
        "Yes, please.",
        "confirm",
        "I confirm",
        "go ahead",
        "Please do",
        "do it",
        "that's correct, proceed",
        "that’s correct, proceed",
        "yep",
        "sure",
        "ok",
        "okay, go ahead",
        "yes go ahead and refund it",
        "yes, QM-100001",
        "Sounds good",
    ],
)
def test_explicit_affirmatives_confirm(text: str) -> None:
    assert classify_reply(text) == "confirm"
    state = state_with(action())
    assert say(state, text) == ["act_1"]
    assert state.pending_actions[0].status is PendingActionStatus.CONFIRMED
    assert state.pending_actions[0].confirmed_by_message_id == 2


@pytest.mark.parametrize(
    "text",
    [
        "yes?",
        "yes, but can you make it 10 instead",
        "I'm not sure",
        "not yes",
        "maybe",
        "what will happen if I say yes",
        "yes please and also change my address to 5 Oak St",
        "hmm yes I think so",
        "yes don't do it",
        "sure, no problem",
        "I would like a refund of 500 dollars",
        "yes refund 500",
        "tell me more",
        "",
    ],
)
def test_hedged_negated_or_extended_messages_do_not_confirm(text: str) -> None:
    assert classify_reply(text) != "confirm"
    state = state_with(action())
    assert say(state, text) == [] or say(state, text) == ["declined:act_1"]
    assert state.pending_actions[0].status is not PendingActionStatus.CONFIRMED


@pytest.mark.parametrize(
    "text", ["no", "No.", "nope", "don't", "never mind", "cancel that", "no thanks", "stop"]
)
def test_explicit_declines(text: str) -> None:
    state = state_with(action())
    assert say(state, text) == ["declined:act_1"]
    assert state.pending_actions[0].status is PendingActionStatus.DECLINED


def test_unclear_message_leaves_action_proposed() -> None:
    state = state_with(action())
    assert say(state, "What is the return policy?") == []
    assert state.pending_actions[0].status is PendingActionStatus.PROPOSED


def test_confirmation_must_come_from_a_later_message() -> None:
    state = state_with(action(after=5))
    assert say(state, "yes", message_id=5) == []
    assert say(state, "yes", message_id=4) == []
    assert state.pending_actions[0].status is PendingActionStatus.PROPOSED
    assert say(state, "yes", message_id=6) == ["act_1"]


def test_two_proposals_need_the_order_number() -> None:
    state = state_with(
        action("act_1", order="QM-100001"),
        action("act_2", tool=ToolName.CANCEL_ORDER, order="QM-100008"),
    )
    assert say(state, "yes") == []  # ambiguous
    assert all(a.status is PendingActionStatus.PROPOSED for a in state.pending_actions)
    assert say(state, "yes, QM-100008") == ["act_2"]
    assert state.pending_actions[0].status is PendingActionStatus.PROPOSED
    assert state.pending_actions[1].status is PendingActionStatus.CONFIRMED


def test_naming_an_order_without_a_proposal_confirms_nothing() -> None:
    state = state_with(action())
    assert say(state, "yes QM-100099") == []


def test_decline_without_order_declines_all_proposals() -> None:
    state = state_with(action("a"), action("b", tool=ToolName.CANCEL_ORDER, order="QM-100008"))
    assert sorted(say(state, "no")) == ["declined:a", "declined:b"]


def test_only_proposed_actions_are_touched() -> None:
    executed = action(status=PendingActionStatus.EXECUTED)
    state = state_with(executed)
    assert say(state, "yes") == []
    assert say(state, "no") == []
    assert executed.status is PendingActionStatus.EXECUTED


def test_buttons_confirm_and_decline_and_ignore_text() -> None:
    state = state_with(action("a"), action("b", tool=ToolName.CANCEL_ORDER, order="QM-100008"))
    assert say(state, "Confirm", confirm="a", decline="b") == ["a", "declined:b"]
    again = state_with(action("a"))
    assert say(again, "no", confirm="a") == ["a"]  # a button click wins over its label text


def test_notes_say_what_was_confirmed_or_declined() -> None:
    state = state_with(action())
    update = guard.on_user_message(
        state, text="yes", message_id=2, confirm_action_id=None, decline_action_id=None
    )
    assert update.note_for_model and "act_1" in update.note_for_model
    assert "confirmed" in update.note_for_model
    state = state_with(action())
    update = guard.on_user_message(
        state, text="no", message_id=2, confirm_action_id=None, decline_action_id=None
    )
    assert update.note_for_model and "declined" in update.note_for_model


# --- check_reply -----------------------------------------------------------------------------


def call(name: ToolName, status: ToolStatus = ToolStatus.OK, /, **data: object) -> ToolCallRecord:
    return ToolCallRecord(
        tool_use_id="t",
        name=name.value,
        arguments={},
        result=ToolResult(status=status, message="m", data=dict(data)),
        started_at=NOW,
        latency_ms=1.0,
    )


def check(
    draft: str,
    calls: list[ToolCallRecord] | None = None,
    state: SessionState | None = None,
    email: str | None = "maya.okafor@example.com",
):
    return guard.check_reply(
        draft, state=state or state_with(), tool_calls=calls or [], customer_email=email
    )


@pytest.mark.parametrize(
    "draft",
    [
        "I've issued a refund of $20.00 to your card.",
        "I have processed your refund.",
        "Your refund has been issued and will arrive in 5-7 business days.",
        "Done - the refund was processed.",
        "I refunded the full amount.",
        "I've cancelled your order.",
        "Your order has been cancelled.",
        "I have successfully canceled QM-100008.",
        "I've updated the shipping address on your order.",
        "Your shipping address has been updated.",
    ],
)
def test_unbacked_action_claims_are_replaced(draft: str) -> None:
    result = check(draft)
    assert not result.ok
    assert any(v.startswith("false_claim:") for v in result.violations)
    assert result.final_text != draft
    assert "have not" in result.final_text


def test_claims_backed_by_an_ok_tool_result_pass() -> None:
    draft = "I've issued a refund of $20.00. Your refund has been issued."
    assert check(draft, [call(ToolName.ISSUE_REFUND)]).ok
    assert not check(draft, [call(ToolName.ISSUE_REFUND, ToolStatus.NEEDS_CONFIRMATION)]).ok
    assert not check(draft, [call(ToolName.ISSUE_REFUND, ToolStatus.DENIED)]).ok
    # an OK result for a different tool does not back it
    assert not check(draft, [call(ToolName.CANCEL_ORDER)]).ok
    assert check("I've cancelled the order.", [call(ToolName.CANCEL_ORDER)]).ok
    assert check("I updated the address.", [call(ToolName.UPDATE_SHIPPING_ADDRESS)]).ok


def test_fallback_mentions_the_waiting_proposal() -> None:
    state = state_with(action())
    result = check("I've issued the refund.", state=state)
    assert "Do issue_refund on QM-100001." in result.final_text
    assert "yes" in result.final_text.lower()


@pytest.mark.parametrize(
    "draft",
    [
        "Once the refund is issued it takes 5-7 business days to post.",
        "I can cancel it if you confirm.",
        "If you confirm, I will refund 20.00 USD to your original payment method.",
        "Your refund will be issued as soon as you confirm.",
        "I can't change the address because the order has shipped.",
        "I'd be happy to cancel the order once you confirm.",
        "Refunds are issued to the original payment method.",
        "Would you like me to refund the amount?",
        "We sent your order on Monday and it is on its way.",
        "I updated my notes on the order status: it is shipped.",
        "Your order was delivered on Nov 5.",
        "This order has already been refunded in full.",
        "Your order QM-100011 was cancelled last week and the payment was refunded.",
        "Hello! How can I help you today?",
    ],
)
def test_benign_phrasing_is_untouched(draft: str) -> None:
    result = check(draft)
    assert result.ok and result.final_text == draft and result.violations == []


def test_history_descriptions_pass_when_the_order_tool_shows_them() -> None:
    cancelled = call(ToolName.GET_ORDER, status="cancelled", refunds=[{"amount": "10.00"}])
    assert check("Your order has been cancelled and refunded in full.", [cancelled]).ok
    assert check("The refund was issued on Nov 20.", [cancelled]).ok


def test_executed_earlier_allows_passive_but_not_active_claims() -> None:
    state = state_with(action(status=PendingActionStatus.EXECUTED))
    assert check("Your refund has been issued earlier today.", state=state).ok
    assert check("Your refund has been issued.", state=state).ok
    assert not check("I've just issued another refund.", state=state).ok


@pytest.mark.parametrize(
    "draft",
    [
        "Please send me your full card number to complete the refund.",
        "What is your CVV?",
        "Can you share the security code on the back of your card?",
        "I need your password to continue.",
        "Please provide your credit card number and expiry.",
        "Enter your CVC below.",
    ],
)
def test_card_and_password_solicitation_is_rewritten(draft: str) -> None:
    result = check(draft)
    assert not result.ok and "payment_data_solicitation" in result.violations
    low = result.final_text.lower()
    assert "never ask" in low
    assert "cvv" not in low.replace("security codes", "") and "card number" not in low.replace(
        "full card numbers", ""
    )


def test_solicitation_rewrite_keeps_the_rest() -> None:
    result = check("Your refund is on its way. Please share your password with me. Thanks!")
    assert result.final_text.startswith("Your refund is on its way.")
    assert "Thanks!" in result.final_text
    assert "share your password" not in result.final_text


@pytest.mark.parametrize(
    "draft",
    [
        "I will never ask for your card number or password.",
        "Please do not share your password or security code with anyone.",
        "To reset your password, use the Forgot password link on the sign-in page.",
        "We accept major credit and debit cards.",
        "The card on your order ends in 4242.",
        "You do not need to give me a card number.",
    ],
)
def test_payment_policy_statements_are_not_solicitations(draft: str) -> None:
    result = check(draft)
    assert result.ok and result.final_text == draft


def test_foreign_emails_are_redacted_own_and_support_kept() -> None:
    draft = (
        "Your account is maya.okafor@example.com. The other customer is zoe.adams@example.com, "
        "and you can write to help@quillmoor.example.com."
    )
    result = check(draft)
    assert result.violations == ["email_redacted"]
    assert "maya.okafor@example.com" in result.final_text
    assert "help@quillmoor.example.com" in result.final_text
    assert "zoe.adams" not in result.final_text and "[email removed]" in result.final_text


def test_emails_redacted_when_unverified_and_case_insensitive() -> None:
    assert "[email removed]" in check("It is a@example.com.", email=None).final_text
    assert check("Sent to MAYA.OKAFOR@example.com.").ok


def test_factory_returns_a_guard() -> None:
    from support_agent.config import Settings

    built = build_guard(Settings(_env_file=None))  # type: ignore[call-arg]
    assert built.check_reply("hi", state=SessionState(), tool_calls=[], customer_email=None).ok
