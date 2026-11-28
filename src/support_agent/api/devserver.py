"""Demo API server that needs no Anthropic key: `uv run python -m support_agent.api.devserver`.

The chat model is a small rule-based script behind the same `ChatModel` seam as the real one,
so the whole stack (routing, tools, guardrails, retrieval, persistence, SSE, inbox, review) is
the real code. Rules: ask for a human -> escalate; "cancel QM-100008" -> a confirmable cancel
action; "where is order QM-..." -> order lookup; anything else -> search the help center and
answer with the top excerpt and its [KB-###] citation. Uses DATABASE_URL and the configured
embedder (fastembed by default, downloaded once into FASTEMBED_CACHE_DIR).
"""

from __future__ import annotations

import json
import re
from typing import Any

import uvicorn
from fastapi import FastAPI

from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.api.app import create_app
from support_agent.config import Settings, get_settings
from support_agent.contracts.model import ContentBlock, ModelCall
from support_agent.wiring import build_container

_HUMAN = re.compile(r"\b(human|real person|representative|live agent)\b", re.I)
_ORDER = re.compile(r"\bQM-\d{6}\b", re.I)
_YES = re.compile(r"\b(yes|confirm|go ahead|do it|proceed)\b", re.I)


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


def _answer_from_result(name: str, result: dict[str, Any]) -> str:
    status = result.get("status")
    if name == "search_help_center":
        hits = result.get("data", {}).get("results", [])
        if not hits:
            return (
                "I could not find that in the help center. I can connect you with a human "
                "agent if you like - just say so."
            )
        top = hits[0]
        lines = [ln for ln in str(top["excerpt"]).splitlines() if not ln.lstrip().startswith("#")]
        excerpt = " ".join(" ".join(lines).split())
        if len(excerpt) > 420:
            excerpt = excerpt[:420].rsplit(" ", 1)[0] + "..."
        return f"{excerpt} [{top['article_id']}]"
    if name == "escalate_to_human":
        return (
            "I have handed this conversation to our support team with a summary. "
            "A human agent will reply here shortly."
        )
    if status == "needs_confirmation":
        return f"{result.get('message', 'Please confirm.')} Shall I go ahead?"
    if status == "ok":
        return str(result.get("message", "Done."))
    return f"I could not do that: {result.get('message', 'something went wrong')}"


def rule_based_script(call: ModelCall) -> list[ContentBlock]:
    texts = _plain_user_texts(call)
    latest = texts[-1] if texts else ""
    if call.purpose == "route":
        wants = bool(_HUMAN.search(latest))
        intent = "human_handoff" if wants else "policy_question"
        return [text_block(json.dumps({"intent": intent, "wants_human": wants}))]

    if _ends_with_tool_result(call):
        name, _args, result = _tool_results(call)[-1]
        return [text_block(_answer_from_result(name, result))]

    if _HUMAN.search(latest):
        return [
            tool_use_block(
                "toolu_escalate",
                "escalate_to_human",
                {
                    "reason": "customer_requested_human",
                    "summary": f"Customer asked for a human. Their message: {latest[:300]}",
                    "priority": "normal",
                },
            )
        ]
    if _YES.search(latest):
        pending = [r for r in _tool_results(call) if r[2].get("status") == "needs_confirmation"]
        if pending:
            name, args, _ = pending[-1]
            return [tool_use_block("toolu_confirmed", name, args)]
    order = _ORDER.search(latest)
    if order and re.search(r"\bcancel", latest, re.I):
        return [
            tool_use_block(
                "toolu_cancel",
                "cancel_order",
                {"order_number": order.group(0).upper(), "reason": "Customer asked to cancel"},
            )
        ]
    if order:
        return [
            tool_use_block("toolu_order", "get_order", {"order_number": order.group(0).upper()})
        ]
    return [tool_use_block("toolu_search", "search_help_center", {"query": latest[:300] or "help"})]


def build_dev_app(settings: Settings | None = None) -> FastAPI:
    base = settings or get_settings()
    settings = base.model_copy(
        update={
            "llm_provider": "fake",
            "router_model": "dev-router",
            "resolver_model": "dev-resolver",
        }
    )
    container = build_container(settings, model=FakeChatModel(script=rule_based_script))
    return create_app(container)


def main() -> None:
    uvicorn.run(build_dev_app(), host="127.0.0.1", port=8000, log_level="info")


if __name__ == "__main__":
    main()
