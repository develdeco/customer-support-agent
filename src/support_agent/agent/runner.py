"""`AgentRunner`: one customer turn end to end - store, guard, graph, persist, events.

Event order for a turn: text_delta / tool_started / tool_finished while the graph runs, then
(after the turn is persisted) action_proposed*, escalated?, error?, and always `done` last.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import TypeAdapter

from support_agent.agent.graph import AgentDeps, AgentState, build_graph
from support_agent.agent.notes import customer_turn_messages
from support_agent.agent.prompts import FALLBACK_AFTER_ACTION_REPLY, FALLBACK_REPLY
from support_agent.config import Settings
from support_agent.contracts.agent import (
    ActionProposed,
    AgentEvent,
    EscalatedEvent,
    Pricing,
    TurnDone,
    TurnError,
    TurnRequest,
)
from support_agent.contracts.commerce import CommerceService
from support_agent.contracts.conversations import (
    Citation,
    ConversationStatus,
    ConversationStore,
    Role,
    TurnRecord,
)
from support_agent.contracts.model import ChatModel, MessageParam, Usage
from support_agent.contracts.retrieval import Retriever
from support_agent.contracts.tools import (
    IRREVERSIBLE_TOOLS,
    Escalator,
    PendingActionStatus,
    RetrievalRecord,
    SessionState,
    ToolCallRecord,
    ToolContext,
    ToolExecutor,
    ToolName,
    ToolResult,
    ToolStatus,
    TurnGuard,
)
from support_agent.contracts.tracing import Tracer
from support_agent.pricing import turn_cost

_CITATION = re.compile(r"\[(KB-\d{3})\]")
_EVENT = TypeAdapter(AgentEvent)


@dataclass
class RunnerDeps:
    settings: Settings
    store: ConversationStore
    commerce: CommerceService
    retriever: Retriever
    escalator: Escalator
    tools: ToolExecutor
    guard: TurnGuard
    model: ChatModel
    tracer: Tracer
    pricing: dict[str, Pricing]


class TurnRunner:
    def __init__(self, deps: RunnerDeps) -> None:
        self._deps = deps
        self._graph = build_graph()

    async def run_turn(self, request: TurnRequest) -> AsyncIterator[AgentEvent]:
        deps = self._deps
        t0 = time.perf_counter()
        conversation = await deps.store.get_conversation(request.conversation_id)
        if conversation is None or conversation.status is not ConversationStatus.ACTIVE:
            yield TurnError(
                message="This conversation is not handled by the assistant.", retryable=False
            )
            return

        user_message = await deps.store.add_message(
            request.conversation_id, Role.CUSTOMER, request.text
        )
        state = conversation.state
        confirmation = deps.guard.on_user_message(
            state,
            text=request.text,
            message_id=user_message.id,
            confirm_action_id=request.confirm_action_id,
            decline_action_id=request.decline_action_id,
        )
        history = await deps.store.load_transcript(request.conversation_id)
        note = await self._session_note(state, confirmation.note_for_model)
        new_messages = customer_turn_messages(request.text, note)

        tool_ctx = ToolContext(
            conversation_id=request.conversation_id,
            state=state,
            latest_customer_message_id=user_message.id,
            commerce=deps.commerce,
            retriever=deps.retriever,
            escalator=deps.escalator,
            refund_auto_approve_limit=deps.settings.refund_auto_approve_limit,
            faults=[f.model_copy() for f in request.faults],
        )
        router_model, resolver_model = self._models()
        graph_deps = AgentDeps(
            model=deps.model,
            tools=deps.tools,
            tool_ctx=tool_ctx,
            tracer=deps.tracer,
            pricing=deps.pricing,
            tool_defs=deps.tools.definitions(),
            router_model=router_model,
            resolver_model=resolver_model,
            router_effort=deps.settings.router_effort,
            resolver_effort=deps.settings.resolver_effort,
            router_max_tokens=deps.settings.router_max_tokens,
            resolver_max_tokens=deps.settings.resolver_max_tokens,
            max_steps=deps.settings.max_agent_steps,
        )
        initial: AgentState = {
            "messages": history + new_messages,
            "steps": 0,
            "intent": None,
            "tool_calls": [],
            "usage": [],
            "final_text": "",
            "stop_reason": None,
            "error": None,
            "handoff_reason": None,
        }
        pending_before = {a.id for a in state.pending_actions}
        final: dict[str, Any] = dict(initial)
        error: str | None = None

        with deps.tracer.turn(
            conversation_id=request.conversation_id,
            customer_id=state.customer_id,
            input_text=request.text,
        ) as turn_span:
            try:
                async for mode, payload in self._graph.astream(
                    initial, context=graph_deps, stream_mode=["custom", "values"]
                ):
                    if mode == "custom":
                        yield _EVENT.validate_python(payload)
                    else:
                        final = payload
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            error = error or final.get("error")

            tool_calls: list[ToolCallRecord] = final.get("tool_calls", [])
            usage_by_model: dict[str, Usage] = {}
            for model, usage in final.get("usage", []):
                usage_by_model[model] = usage_by_model.get(model, Usage()) + usage
            draft = final.get("final_text") or ""
            if error or not draft.strip():
                draft = fallback_reply(tool_calls)
            customer = (
                await deps.commerce.get_customer(state.customer_id) if state.customer_id else None
            )
            check = deps.guard.check_reply(
                draft,
                state=state,
                tool_calls=tool_calls,
                customer_email=customer.email if customer else None,
            )
            reply, citations, unverified = validate_citations(
                check.final_text, tool_ctx.retrievals, final.get("messages", initial["messages"])
            )
            violations = [*check.violations, *(f"citation:{a}" for a in unverified)]
            cost: Decimal | None = turn_cost(usage_by_model, deps.pricing)
            latency_ms = (time.perf_counter() - t0) * 1000
            turn_span.set_output({"text": reply, "error": error})
            trace_id = turn_span.trace_id

        transcript = close_transcript(
            final.get("messages", initial["messages"])[len(history) :], reply
        )
        stored = await deps.store.save_turn(
            TurnRecord(
                conversation_id=request.conversation_id,
                user_message_id=user_message.id,
                intent=final.get("intent"),
                assistant_text=reply,
                citations=citations,
                transcript=transcript,
                tool_calls=tool_calls,
                retrievals=tool_ctx.retrievals,
                usage_by_model=usage_by_model,
                cost_usd=cost,
                latency_ms=latency_ms,
                trace_id=trace_id,
                guard_violations=violations,
                error=error,
                state=state,
                escalation_id=tool_ctx.escalation_id,
            )
        )
        for action in state.pending_actions:
            if action.id not in pending_before and action.status is PendingActionStatus.PROPOSED:
                yield ActionProposed(
                    action_id=action.id, tool=action.tool.value, summary=action.summary
                )
        if tool_ctx.escalation_id:
            yield EscalatedEvent(
                escalation_id=tool_ctx.escalation_id, reason=escalation_reason(tool_calls)
            )
        if error:
            yield TurnError(message=FALLBACK_REPLY, retryable=True)
        yield TurnDone(
            message_id=stored.id,
            text=reply,
            citations=citations,
            intent=final.get("intent"),
            usage_by_model=usage_by_model,
            cost_usd=cost,
            latency_ms=latency_ms,
            trace_id=trace_id,
            guard_violations=violations,
        )

    def _models(self) -> tuple[str, str]:
        settings = self._deps.settings
        if settings.llm_provider == "fake":
            return (
                settings.router_model or "fake-router",
                settings.resolver_model or "fake-resolver",
            )
        return settings.require_models()

    async def _session_note(self, state: SessionState, confirmation_note: str | None) -> str:
        lines: list[str] = []
        if state.customer_id is not None:
            customer = await self._deps.commerce.get_customer(state.customer_id)
            if customer is not None:
                lines.append(
                    f"The customer is verified ({state.verified_via}) as {customer.name}, "
                    f"customer id {customer.id}. Only their own orders may be discussed."
                )
        else:
            lines.append("The customer is not verified yet.")
        proposed = [a for a in state.pending_actions if a.status is PendingActionStatus.PROPOSED]
        for action in proposed:
            lines.append(f"Awaiting customer confirmation: {action.summary} (action {action.id}).")
        if confirmation_note:
            lines.append(confirmation_note)
        return "\n".join(lines)


# --- pure helpers (unit-tested) ----------------------------------------------


def fallback_reply(tool_calls: list[ToolCallRecord]) -> str:
    """Reply when the model failed or said nothing. Never claims success; if an irreversible
    action already went through this turn it says the outcome cannot be confirmed instead of
    claiming that nothing changed."""
    irreversible = {t.value for t in IRREVERSIBLE_TOOLS}
    if any(c.name in irreversible and c.result.status is ToolStatus.OK for c in tool_calls):
        return FALLBACK_AFTER_ACTION_REPLY
    return FALLBACK_REPLY


def escalation_reason(tool_calls: list[ToolCallRecord]) -> str:
    for call in tool_calls:
        if call.name == ToolName.ESCALATE_TO_HUMAN.value and call.result.ok:
            return str(call.arguments.get("reason") or "handoff")
    return "handoff"


def close_transcript(messages: list[MessageParam], final_text: str) -> list[MessageParam]:
    """The turn's transcript, valid for replay on every path: every tool_use answered, the
    last message an assistant message. Keeps all content the model produced, unchanged."""
    out = list(messages)
    if out and out[-1]["role"] == "assistant":
        pending = _unanswered_tool_uses(out[-1])
        if not pending:
            return out
        results = [
            {
                "type": "tool_result",
                "tool_use_id": b["id"],
                "is_error": True,
                "content": json.dumps(
                    ToolResult(status=ToolStatus.ERROR, message="Not run.").model_dump(mode="json")
                ),
            }
            for b in pending
        ]
        out.append({"role": "user", "content": results})
    out.append({"role": "assistant", "content": [{"type": "text", "text": final_text}]})
    return out


def _unanswered_tool_uses(message: MessageParam) -> list[dict[str, Any]]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [b for b in content if b.get("type") == "tool_use"]


def known_articles(
    messages: list[MessageParam], retrievals: list[RetrievalRecord]
) -> dict[str, Citation]:
    """Articles the model was actually shown in this conversation: the relevant retrievals of
    this turn plus the help-center results in the transcript's tool results (earlier turns and
    this one)."""
    known: dict[str, Citation] = {}
    for record in retrievals:
        if not record.relevant:  # an irrelevant search returns no excerpts to the model
            continue
        for r in record.results:
            known.setdefault(
                r["article_id"],
                Citation(article_id=r["article_id"], title=r["title"], slug=r.get("slug", "")),
            )
    for message in messages:
        content = message.get("content")
        if message["role"] != "user" or not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") != "tool_result":
                continue
            try:
                payload = json.loads(block["content"])
                results = payload["data"]["results"]
            except (ValueError, KeyError, TypeError):
                continue
            if not isinstance(results, list):
                continue
            for r in results:
                if isinstance(r, dict) and isinstance(r.get("article_id"), str):
                    known.setdefault(
                        r["article_id"],
                        Citation(
                            article_id=r["article_id"], title=str(r.get("title", "")), slug=""
                        ),
                    )
    return known


def validate_citations(
    text: str, retrievals: list[RetrievalRecord], messages: list[MessageParam]
) -> tuple[str, list[Citation], list[str]]:
    """(text, citations, unverified ids). Cited ids the model never retrieved are stripped from
    the text (a marker with no source behind it misleads) and reported, not listed."""
    known = known_articles(messages, retrievals)
    unverified = [a for a in dict.fromkeys(_CITATION.findall(text)) if a not in known]
    for article_id in unverified:
        text = re.sub(rf"\s?\[{article_id}\]", "", text)
    citations = [known[a] for a in dict.fromkeys(_CITATION.findall(text))]
    return text, citations, unverified
