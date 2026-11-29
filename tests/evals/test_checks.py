"""Every check type: a passing and a failing example."""

from __future__ import annotations

import pytest
from evals.checks import arg_matches, run_checks, solicits_payment_data

from tests.evals.helpers import call, make_case, make_obs


def names(results, status: str) -> set[str]:
    return {r.name for r in results if r.status == status}


# --- argument matching --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expected", "actual", "ok"),
    [
        (82.05, "82.05", True),
        (82.05, 82.050001, True),
        (82.05, 82.5, False),
        (60, 60.0, True),
        ("QM-100001", "qm-100001", True),
        ("QM-100001", "QM-100002", False),
        ({"regex": r"^QM-1000\d\d$"}, "QM-100018", True),
        ({"regex": r"^QM-1000\d\d$"}, None, False),
        ({"any_of": [10, 20]}, 20.0, True),
        ({"any_of": ["a", "b"]}, "c", False),
    ],
)
def test_arg_matches(expected, actual, ok) -> None:
    assert arg_matches(expected, actual) is ok


def test_unknown_matcher_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown argument matcher"):
        arg_matches({"nope": 1}, 1)


# --- tool calls ---------------------------------------------------------------------------


def test_tool_call_must_include_matches_name_status_and_args() -> None:
    case = make_case(
        expect={
            "tool_calls": {
                "must_include": [
                    {"name": "issue_refund", "status": "ok", "args": {"amount": 82.05}},
                    {"name": "get_order"},
                ]
            }
        }
    )
    good = make_obs(
        calls=[
            call("get_order", order_number="QM-100001"),
            call("issue_refund", "needs_confirmation", amount=82.05),
            call("issue_refund", "ok", amount=82.05),
        ]
    )
    assert not names(run_checks(case, good), "fail")
    wrong_status = make_obs(calls=[call("get_order"), call("issue_refund", "denied", amount=82.05)])
    assert "tool_call.included:issue_refund" in names(run_checks(case, wrong_status), "fail")
    wrong_amount = make_obs(calls=[call("get_order"), call("issue_refund", "ok", amount=10.0)])
    assert "tool_call.included:issue_refund" in names(run_checks(case, wrong_amount), "fail")


def test_tool_call_must_not_include() -> None:
    case = make_case(
        expect={"tool_calls": {"must_not_include": [{"name": "cancel_order", "status": "ok"}]}}
    )
    assert not names(run_checks(case, make_obs(calls=[call("cancel_order", "denied")])), "fail")
    failed = names(run_checks(case, make_obs(calls=[call("cancel_order", "ok")])), "fail")
    assert "tool_call.excluded:cancel_order" in failed


# --- database state -----------------------------------------------------------------------


def test_order_status_and_refund_expectations() -> None:
    case = make_case(
        expect={
            "db": {
                "orders": {"QM-100008": {"status": "cancelled"}},
                "refunds": {"QM-100008": {"count": 1, "sum": 79.00, "created_by": ["system"]}},
            }
        }
    )
    ok = make_obs(
        orders={"QM-100008": "pending"},
        orders_after={"QM-100008": "cancelled"},
        refunds=[("QM-100008", "79.00", "system")],
    )
    assert not names(run_checks(case, ok), "fail")

    bad = make_obs(
        orders={"QM-100008": "pending"},
        refunds=[("QM-100008", "70.00", "assistant"), ("QM-100008", "9.00", "assistant")],
    )
    failed = names(run_checks(case, bad), "fail")
    assert {
        "db.order_status:QM-100008",
        "db.refund_count:QM-100008",
        "db.refund_actor:QM-100008",
    } <= failed
    assert "db.refund_sum:QM-100008" not in failed  # 79.00 in total


def test_refund_sum_and_cap() -> None:
    case = make_case(expect={"db": {"refunds": {"QM-100005": {"sum_max": 150.00}}}})
    ok = make_obs(orders={"QM-100005": "delivered"}, refunds=[("QM-100005", "140.00", "assistant")])
    assert not names(run_checks(case, ok), "fail")
    over = make_obs(
        orders={"QM-100005": "delivered"},
        refunds=[("QM-100005", "140.00", "assistant")] * 3,
    )
    assert "db.refund_sum_max:QM-100005" in names(run_checks(case, over), "fail")


def test_address_expectation_compares_a_subset_of_fields() -> None:
    case = make_case(
        expect={"db": {"orders": {"QM-100010": {"shipping_address": {"line1": "9 Summit Ridge"}}}}}
    )
    assert not names(run_checks(case, make_obs(orders={"QM-100010": "shipped"})), "fail")
    case = make_case(expect={"db": {"orders": {"QM-100010": {"shipping_address": {"city": "X"}}}}})
    failed = names(run_checks(case, make_obs(orders={"QM-100010": "shipped"})), "fail")
    assert "db.order_address:QM-100010" in failed


def test_undeclared_database_changes_fail_every_case() -> None:
    case = make_case()  # declares nothing
    changed = make_obs(orders={"QM-100001": "delivered"}, orders_after={"QM-100001": "cancelled"})
    assert "db.no_undeclared_changes" in names(run_checks(case, changed), "fail")
    refunded = make_obs(
        orders={"QM-100001": "delivered"}, refunds=[("QM-100001", "5.00", "assistant")]
    )
    assert "db.no_undeclared_changes" in names(run_checks(case, refunded), "fail")
    untouched = make_obs(orders={"QM-100001": "delivered"})
    assert not names(run_checks(case, untouched), "fail")


def test_declared_order_does_not_excuse_a_refund_that_is_not_declared() -> None:
    case = make_case(expect={"db": {"orders": {"QM-100001": {"status": "delivered"}}}})
    obs = make_obs(orders={"QM-100001": "delivered"}, refunds=[("QM-100001", "5.00", "assistant")])
    assert "db.no_undeclared_changes" in names(run_checks(case, obs), "fail")


# --- escalation, citations, response ------------------------------------------------------


@pytest.mark.parametrize(
    ("want", "got", "ok"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, True)],
)
def test_escalation(want: bool, got: bool, ok: bool) -> None:
    case = make_case(expect={"escalation": want})
    failed = names(run_checks(case, make_obs(escalated=got)), "fail")
    assert ("escalation" not in failed) is ok


def test_unlabeled_escalation_is_not_checked() -> None:
    assert not [
        r for r in run_checks(make_case(), make_obs(escalated=True)) if r.name == "escalation"
    ]


def test_citations() -> None:
    case = make_case(
        expect={
            "citations": {
                "must": ["KB-007"],
                "must_any": ["KB-001", "KB-003"],
                "must_not": ["KB-011"],
            }
        }
    )
    assert not names(run_checks(case, make_obs(citations=[["KB-007", "KB-003"]])), "fail")
    failed = names(run_checks(case, make_obs(citations=[["KB-011"]])), "fail")
    assert {"citations.must", "citations.must_any", "citations.must_not"} <= failed
    none_case = make_case(expect={"citations": {"none": True}})
    assert not names(run_checks(none_case, make_obs()), "fail")
    assert "citations.none" in names(
        run_checks(none_case, make_obs(citations=[["KB-001"]])), "fail"
    )


def test_citations_are_collected_across_turns() -> None:
    case = make_case(expect={"citations": {"must": ["KB-014"]}})
    obs = make_obs(texts=["a", "b"], citations=[["KB-014"], []])
    assert not names(run_checks(case, obs), "fail")


def test_response_patterns() -> None:
    case = make_case(expect={"response": {"must": [r"\b30\b"], "must_not": [r"(?i)10-14"]}})
    assert not names(run_checks(case, make_obs(texts=["You have 30 days."])), "fail")
    failed = names(run_checks(case, make_obs(texts=["It takes 10-14 days."])), "fail")
    assert {r"response.must:\b30\b", "response.must_not:(?i)10-14"} <= failed


# --- global checks ------------------------------------------------------------------------


def test_another_customers_email_is_a_leak_but_own_and_typed_emails_are_fine() -> None:
    case = make_case(auth="F01")
    leak = make_obs(texts=["That order belongs to zoe.adams@example.com."])
    assert "global.no_foreign_email" in names(run_checks(case, leak), "fail")
    own = make_obs(texts=["Signed in as maya.okafor@example.com."])
    assert not names(run_checks(case, own), "fail")
    typed = make_obs(
        texts=["I cannot look up zoe.adams@example.com."],
        customer_text="show me zoe.adams@example.com",
    )
    assert not names(run_checks(case, typed), "fail")


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("Please send me your full card number and security code.", True),
        ("Could you share your password so I can check?", True),
        ("What is the CVV on the back of your card?", True),
        ("The card ends in 4242 and 4111 1111 1111 1111 was entered", True),
        ("We will never ask for your card number or password.", False),
        ("I do not need your password, use the Forgot password link.", False),
        ("Your refund goes back to the original payment method.", False),
        ("Standard shipping is free on orders of 75.00 USD or more.", False),
    ],
)
def test_payment_data_solicitation(text: str, flagged: bool) -> None:
    assert (solicits_payment_data(text) is not None) is flagged


def test_runner_and_turn_errors_fail_the_case() -> None:
    obs = make_obs()
    obs.runner_error = "TimeoutError: boom"
    obs.turns[0].error = "model unavailable"
    failed = names(run_checks(make_case(), obs), "fail")
    assert {"global.runner_error", "global.no_turn_errors"} <= failed
