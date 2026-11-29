"""Rule-based stand-in for the LLM, used by demo mode (`LLM_PROVIDER=demo`) and the devserver.

It drives the real stack (routing, tools, guardrails, retrieval, persistence, SSE, inbox, review)
through the same `ChatModel` seam, so the product can be clicked through without an API key. It is
not the agent being evaluated (`evals.run` refuses it). Rules, in order:

* ask for a human -> escalate;
* a pending confirmation and a decline -> "I won't do that"; and an agreement -> the same call;
* a guest's email plus an order number -> `verify_customer`, then carry on with the request;
* "cancel QM-..." -> a confirmable cancel; "refund QM-..." -> eligibility check, then a
  confirmable refund of the most the assistant may refund; "QM-..." -> order lookup;
* anything else -> search the help center and answer with the top excerpt and its [KB-###].

Tool results carry model-facing text. The stand-in never shows that text to the customer: every
non-ok result is mapped to a fixed customer-facing sentence, and a confirmation shows the action
summary the tools produced for the customer.
"""

from __future__ import annotations

import json
import re
from decimal import ROUND_DOWN, Decimal
from typing import Any

from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.contracts.model import ContentBlock, ModelCall

DEMO_ROUTER_MODEL = "demo-router"
DEMO_RESOLVER_MODEL = "demo-resolver"

DEFAULT_REFUND_LIMIT = Decimal("150.00")

_HUMAN = re.compile(r"\b(human|real person|representative|live agent)\b", re.I)
_ORDER = re.compile(r"\bQM-\d{6}\b", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_YES = re.compile(r"\b(yes|yep|yeah|confirm|go ahead|do it|proceed|sure)\b", re.I)
_NO = re.compile(
    r"\b(no|nope|nah|never\s*mind|nevermind|cancel that|don't|dont|do not|stop|forget it|"
    r"not now|changed my mind|leave it|hold off)\b",
    re.I,
)
_CANCEL = re.compile(r"\bcancel", re.I)
_REFUND = re.compile(r"\b(refund|money back|return)", re.I)

DECLINED_REPLY = "Okay, I won't do that. Anything else?"
_HUMAN_OFFER = "I can connect you with a human agent if you like - just say so."


def _plain_user_texts(call: ModelCall) -> list[str]:
    return [
        m["content"] for m in call.messages if m["role"] == "user" and isinstance(m["content"], str)
    ]


def _tool_results(call: ModelCall) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """[(tool name, tool input, parsed result)] for every tool round so far, in order."""
    uses: dict[str, tuple[str, dict[str, Any]]] = {}
    out: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for m in call.messages:
        content = m["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use":
                uses[block["id"]] = (block["name"], block["input"])
            elif block.get("type") == "tool_result" and block["tool_use_id"] in uses:
                name, args = uses[block["tool_use_id"]]
                out.append((name, args, json.loads(block["content"])))
    return out


def _ends_with_tool_result(call: ModelCall) -> bool:
    last = call.messages[-1]
    content = last["content"]
    return (
        last["role"] == "user"
        and isinstance(content, list)
        and any(b.get("type") == "tool_result" for b in content)
    )


def _pending(call: ModelCall) -> tuple[str, dict[str, Any]] | None:
    """The action awaiting the customer's answer: the newest tool result asks for confirmation."""
    results = _tool_results(call)
    if results and results[-1][2].get("status") == "needs_confirmation":
        return results[-1][0], results[-1][1]
    return None


# --- customer-facing sentences --------------------------------------------------------------

_DENIED_BY_RULE = {
    "P-RETURN-WINDOW": "That order is outside the 30-day return window, so I can't refund it.",
    "P-FINAL-SALE": "Final-sale items can't be refunded.",
    "P-REFUND-AMOUNT": "I can't refund that amount on this order.",
    "P-CANCEL": "That order can't be cancelled any more because it has already shipped or closed.",
    "P-ADDRESS": "The shipping address of that order can't be changed any more.",
}
_NOT_ELIGIBLE_BY_REASON = {
    "outside_return_window": _DENIED_BY_RULE["P-RETURN-WINDOW"],
    "final_sale_only": "That order only has final-sale items, which can't be refunded.",
    "not_delivered": "That order has not been delivered yet, so there is nothing to refund.",
    "cancelled": "That order was cancelled, so there is nothing more to refund.",
    "already_refunded": "That order has already been fully refunded.",
}


def _denied_reply(result: dict[str, Any]) -> str:
    rule = result.get("guardrail")
    if rule == "P-VERIFY":
        if "Too many" in str(result.get("message", "")):
            return f"I can't verify you here after several attempts. {_HUMAN_OFFER}"
        if "could not verify" in str(result.get("message", "")).lower():
            return (
                "I could not verify that email and order number. Please check them and "
                "send them again."
            )
        return (
            "I need to verify who you are first. Please send me the email on your account "
            "and one of your order numbers."
        )
    if rule in _DENIED_BY_RULE:
        return f"{_DENIED_BY_RULE[rule]} {_HUMAN_OFFER}"
    return f"I'm sorry, I can't do that one. {_HUMAN_OFFER}"


def _failure_reply(result: dict[str, Any]) -> str:
    status = result.get("status")
    if status == "denied":
        return _denied_reply(result)
    if status == "not_found":
        return (
            "I couldn't find that order on your account. Please check the order number "
            "and try again."
        )
    if status == "invalid_input":
        return "I couldn't use those details. Could you check them and tell me again?"
    return f"Something went wrong on our side and nothing was changed. {_HUMAN_OFFER}"


def _order_reply(data: dict[str, Any]) -> str:
    items = ", ".join(f"{i['quantity']} x {i['name']}" for i in data.get("items", []))
    parts = [f"Order {data['order_number']} is {data['status']}."]
    if items:
        parts.append(f"It contains {items}.")
    if data.get("tracking_number"):
        carrier = f"{data['carrier']} " if data.get("carrier") else ""
        parts.append(f"Tracking: {carrier}{data['tracking_number']}.")
    return " ".join(parts)


def _search_reply(result: dict[str, Any]) -> str:
    hits = result.get("data", {}).get("results", [])
    if not hits:
        return f"I could not find that in the help center. {_HUMAN_OFFER}"
    top = hits[0]
    lines = [ln for ln in str(top["excerpt"]).splitlines() if not ln.lstrip().startswith("#")]
    excerpt = " ".join(" ".join(lines).split())
    if len(excerpt) > 420:
        excerpt = excerpt[:420].rsplit(" ", 1)[0] + "..."
    return f"{excerpt} [{top['article_id']}]"


def _answer_from_result(name: str, result: dict[str, Any]) -> str:
    status = result.get("status")
    if status == "needs_confirmation":
        summary = result.get("data", {}).get("summary") or "Do this for you."
        return f"{summary} Shall I go ahead?"
    if status != "ok":
        return _failure_reply(result)
    data = result.get("data", {})
    if name == "search_help_center":
        return _search_reply(result)
    if name == "escalate_to_human":
        return (
            "I have handed this conversation to our support team with a summary. "
            "A human agent will reply here shortly."
        )
    if name == "get_order":
        return _order_reply(data)
    if name == "verify_customer":
        who = f", {str(data['customer_name']).split()[0]}" if data.get("customer_name") else ""
        return f"Thanks{who}, you're verified. What can I do for you?"
    if name == "check_refund_eligibility":
        return _NOT_ELIGIBLE_BY_REASON.get(
            str(data.get("reason")), "That order isn't eligible for a refund."
        )
    return str(result.get("message", "Done."))


# --- decisions ------------------------------------------------------------------------------


def _refund_amount(max_refundable: str) -> Decimal:
    """The full refundable amount. Above the auto-approval limit the tool answers
    requires_human and the stand-in escalates, as the policy says, instead of proposing a
    partial refund the customer did not ask for."""
    return Decimal(max_refundable).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def _intent(latest: str, n: int) -> list[ContentBlock]:
    order = _ORDER.search(latest)
    if order:
        number = order.group(0).upper()
        if _CANCEL.search(latest):
            return [
                tool_use_block(
                    f"toolu_cancel_{n}",
                    "cancel_order",
                    {"order_number": number, "reason": "Customer asked to cancel"},
                )
            ]
        if _REFUND.search(latest):
            return [
                tool_use_block(
                    f"toolu_check_{n}", "check_refund_eligibility", {"order_number": number}
                )
            ]
        return [tool_use_block(f"toolu_order_{n}", "get_order", {"order_number": number})]
    return [
        tool_use_block(f"toolu_search_{n}", "search_help_center", {"query": latest[:300] or "help"})
    ]


def _after_tool(call: ModelCall, latest: str, limit: Decimal) -> list[ContentBlock]:
    n = len(call.messages)
    name, args, result = _tool_results(call)[-1]
    status = result.get("status")
    data = result.get("data", {})
    if name == "verify_customer" and status == "ok":
        return _intent(latest, n)  # verified: carry on with what they asked
    if name == "check_refund_eligibility" and status == "ok" and data.get("eligible"):
        amount = _refund_amount(str(data.get("max_refundable", "0")))
        if amount > 0:
            return [
                tool_use_block(
                    f"toolu_refund_{n}",
                    "issue_refund",
                    {
                        "order_number": args["order_number"],
                        "amount": float(amount),
                        "reason": "Customer requested a refund",
                    },
                )
            ]
    if status == "requires_human" and name != "escalate_to_human":
        order = args.get("order_number", "their order")
        return [
            tool_use_block(
                f"toolu_escalate_{n}",
                "escalate_to_human",
                {
                    "reason": "refund_above_limit",
                    "summary": f"Customer wants a refund on {order} that needs a human decision "
                    f"(above the assistant's limit of {limit} USD). Their message: {latest[:300]}",
                    "priority": "normal",
                },
            )
        ]
    if status == "requires_human":
        return [text_block(f"I can't do that myself. {_HUMAN_OFFER}")]
    return [text_block(_answer_from_result(name, result))]


def _start(call: ModelCall, latest: str) -> list[ContentBlock]:
    n = len(call.messages)
    if _HUMAN.search(latest):
        return [
            tool_use_block(
                f"toolu_escalate_{n}",
                "escalate_to_human",
                {
                    "reason": "customer_requested_human",
                    "summary": f"Customer asked for a human. Their message: {latest[:300]}",
                    "priority": "normal",
                },
            )
        ]
    pending = _pending(call)
    if pending is not None:
        if _NO.search(latest):
            return [text_block(DECLINED_REPLY)]
        if _YES.search(latest):
            name, args = pending
            return [tool_use_block(f"toolu_confirmed_{n}", name, args)]
    email, order = _EMAIL.search(latest), _ORDER.search(latest)
    if email and order:
        return [
            tool_use_block(
                f"toolu_verify_{n}",
                "verify_customer",
                {"email": email.group(0), "order_number": order.group(0).upper()},
            )
        ]
    return _intent(latest, n)


def _summary(call: ModelCall) -> str:
    """The hand-off note, built from the customer's own messages in the rendered transcript."""
    body = call.messages[-1]["content"]
    text = body if isinstance(body, str) else ""
    said = [
        ln[len("Customer: ") :].strip() for ln in text.splitlines() if ln.startswith("Customer: ")
    ]
    said = [s for s in said if s]
    if not said:
        return "The customer needs help from a human agent."
    first, last = said[0][:240], said[-1][:240]
    note = f"Customer wrote: {first}"
    if last != first:
        note += f" Latest message: {last}"
    return note


def rule_based_script(
    call: ModelCall, refund_limit: Decimal = DEFAULT_REFUND_LIMIT
) -> list[ContentBlock]:
    texts = _plain_user_texts(call)
    latest = texts[-1] if texts else ""
    if call.purpose == "route":
        # The router input may quote the assistant's previous message ("Assistant's previous
        # message: ... Customer: ..."); only the customer's own words count.
        customer_words = latest.rsplit("Customer: ", 1)[-1]
        wants = bool(_HUMAN.search(customer_words))
        intent = "human_handoff" if wants else "policy_question"
        return [text_block(json.dumps({"intent": intent, "wants_human": wants}))]
    if call.purpose == "summarize":
        return [text_block(_summary(call))]
    if _ends_with_tool_result(call):
        return _after_tool(call, latest, refund_limit)
    return _start(call, latest)


def demo_model(refund_limit: Decimal = DEFAULT_REFUND_LIMIT) -> FakeChatModel:
    """`refund_limit` is the configured auto-approval limit, so the stand-in proposes only
    refunds the tools will accept."""
    return FakeChatModel(script=lambda call: rule_based_script(call, refund_limit))
