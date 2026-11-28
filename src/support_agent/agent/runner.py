"""`AgentRunner`: one customer turn end to end - store, guard, graph, persist, events."""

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
from support_agent.contracts.model import ChatModel, MessageParam, ModelError, Usage
from support_agent.contracts.retrieval import Retriever
from support_agent.contracts.tools import (
    Escalator,
    PendingActionStatus,
    RetrievalRecord,
    SessionState,
    ToolContext,
    ToolExecutor,
    TurnGuard,
)
from support_agent.contracts.tracing import Tracer
from support_agent.pricing import turn_cost

_CITATION = re.compile(r"\[(KB-\d{3})\]")
_EVENT = TypeAdapter(AgentEvent)
FALLBACK_REPLY = (
    "Sorry, something went wrong on my side and I could not finish that. Nothing was changed. "
    "You can try again, or ask me to connect you with a human agent."
)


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
        new_messages: list[MessageParam] = [{"role": "user", "content": request.text}]
        note = await self._session_note(state, confirmation.note_for_model)
        if note:
            new_messages.append({"role": "system", "content": note})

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
            except ModelError as exc:
                error = str(exc)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"

            usage_by_model: dict[str, Usage] = {}
            for model, usage in final.get("usage", []):
                usage_by_model[model] = usage_by_model.get(model, Usage()) + usage
            draft = final.get("final_text") or ""
            if error or not draft.strip():
                draft = FALLBACK_REPLY
            customer = (
                await deps.commerce.get_customer(state.customer_id) if state.customer_id else None
            )
            check = deps.guard.check_reply(
                draft,
                state=state,
                tool_calls=final.get("tool_calls", []),
                customer_email=customer.email if customer else None,
            )
            citations = _citations(check.final_text, tool_ctx.retrievals, history)
            cost: Decimal | None = turn_cost(usage_by_model, deps.pricing)
            latency_ms = (time.perf_counter() - t0) * 1000
            turn_span.set_output({"text": check.final_text, "error": error})
            trace_id = turn_span.trace_id

        transcript = final.get("messages", initial["messages"])[len(history) :]
        if error or not transcript or transcript[-1]["role"] != "assistant":
            # Keep the stored transcript valid for replay: end the turn on an assistant message.
            transcript = [m for m in transcript if m["role"] != "assistant" or not _has_tool_use(m)]
            transcript = _drop_orphan_tool_results(transcript)
            transcript.append(
                {"role": "assistant", "content": [{"type": "text", "text": check.final_text}]}
            )
        stored = await deps.store.save_turn(
            TurnRecord(
                conversation_id=request.conversation_id,
                user_message_id=user_message.id,
                intent=final.get("intent"),
                assistant_text=check.final_text,
                citations=citations,
                transcript=transcript,
                tool_calls=final.get("tool_calls", []),
                retrievals=tool_ctx.retrievals,
                usage_by_model=usage_by_model,
                cost_usd=cost,
                latency_ms=latency_ms,
                trace_id=trace_id,
                guard_violations=check.violations,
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
            yield EscalatedEvent(escalation_id=tool_ctx.escalation_id, reason="handoff")
        if error:
            yield TurnError(message=FALLBACK_REPLY, retryable=True)
        yield TurnDone(
            message_id=stored.id,
            text=check.final_text,
            citations=citations,
            intent=final.get("intent"),
            usage_by_model=usage_by_model,
            cost_usd=cost,
            latency_ms=latency_ms,
            trace_id=trace_id,
            guard_violations=check.violations,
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


def _has_tool_use(message: MessageParam) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(b.get("type") == "tool_use" for b in content)


def _drop_orphan_tool_results(messages: list[MessageParam]) -> list[MessageParam]:
    out: list[MessageParam] = []
    for m in messages:
        content = m.get("content")
        if (
            m["role"] == "user"
            and isinstance(content, list)
            and all(b.get("type") == "tool_result" for b in content)
        ):
            continue
        out.append(m)
    return out


def _citations(
    text: str, retrievals: list[RetrievalRecord], history: list[MessageParam]
) -> list[Citation]:
    known: dict[str, Citation] = {}
    for record in retrievals:
        for r in record.results:
            known.setdefault(
                r["article_id"],
                Citation(article_id=r["article_id"], title=r["title"], slug=r.get("slug", "")),
            )
    history_text = json.dumps(history)
    out: list[Citation] = []
    for article_id in dict.fromkeys(_CITATION.findall(text)):
        if article_id in known:
            out.append(known[article_id])
        elif article_id in history_text:
            out.append(Citation(article_id=article_id, title=article_id, slug=""))
    return out
