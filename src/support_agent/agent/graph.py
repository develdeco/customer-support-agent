"""The agent loop as a LangGraph state machine.

    route -> (handoff | resolve) ; resolve <-> tools ; tools -> (handoff | finalize | resolve)

Stateless per turn (no checkpointer): the runner passes the conversation transcript in and
persists the new tail. Services arrive through `context=` (LangGraph 1.x Runtime).

Invariants (tests in tests/agent):
* Every resolve call of a conversation sends the same system prompt and the same tool list
  (never varied by intent), and the message list only ever grows at the end, so the prompt cache
  and preserved thinking blocks stay valid. The step-cap call keeps the tools and sets
  `tool_choice={"type": "none"}`.
* Every tool_use block in the message list is answered by a tool_result in the next message.
* A refusal or a truncated (max_tokens) tool_use is never executed.
* Tracing wraps calls but never changes control flow.
"""

from __future__ import annotations

import asyncio
import json
import operator
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel

from support_agent.agent.models import ResolveCall
from support_agent.agent.prompts import (
    HANDOFF_REPLY,
    REFUSAL_REPLY,
    RESOLVER_SYSTEM,
    ROUTER_SYSTEM,
    STEP_CAP_REPLY,
    SUMMARIZER_SYSTEM,
    TOOL_FAILURE_HANDOFF_REPLY,
    TRUNCATED_SUFFIX,
)
from support_agent.contracts.agent import Pricing, cost_of
from support_agent.contracts.model import (
    ChatModel,
    ContentBlock,
    MessageParam,
    ModelCall,
    ModelError,
    ModelResponse,
    ToolDefinition,
    Usage,
)
from support_agent.contracts.tools import (
    IRREVERSIBLE_TOOLS,
    ToolCallRecord,
    ToolContext,
    ToolExecutor,
    ToolName,
    ToolResult,
    ToolStatus,
    utcnow,
)
from support_agent.contracts.tracing import Tracer

# Pause before the single graph-level retry of a failed model call (tests set it to 0).
GRAPH_RETRY_DELAY_SECONDS = 0.5
# Failed irreversible tool calls in a row (across turns) before we hand off without the model.
AUTO_ESCALATE_AFTER_FAILURES = 2
SUMMARY_MAX_CHARS = 1500
TRANSCRIPT_MAX_CHARS = 12000

HANDOFF_CUSTOMER = "customer_requested_human"
HANDOFF_TOOL_FAILURE = "tool_failure"


class Route(BaseModel):
    intent: Literal[
        "policy_question",
        "order_status",
        "order_action",
        "account",
        "human_handoff",
        "smalltalk",
        "other",
    ]
    wants_human: bool


class AgentState(TypedDict):
    messages: Annotated[list[MessageParam], operator.add]
    steps: int
    intent: str | None
    tool_calls: Annotated[list[ToolCallRecord], operator.add]
    usage: Annotated[list[tuple[str, Usage]], operator.add]
    final_text: str
    stop_reason: str | None
    error: str | None
    handoff_reason: str | None


@dataclass
class AgentDeps:
    model: ChatModel
    tools: ToolExecutor
    tool_ctx: ToolContext
    tracer: Tracer
    pricing: dict[str, Pricing]
    tool_defs: list[ToolDefinition]  # fetched once per turn, sent unchanged on every call
    router_model: str
    resolver_model: str
    router_effort: str
    resolver_effort: str
    router_max_tokens: int
    resolver_max_tokens: int
    max_steps: int
    # Per-turn mutable bookkeeping (AgentDeps is built fresh for every turn):
    streamed_text: bool = False
    retries_left: int = 1


# --- helpers -----------------------------------------------------------------


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def latest_customer_text(messages: list[MessageParam]) -> str:
    """The customer's latest message text, without session notes or tool results."""
    for message in reversed(messages):
        if message["role"] != "user":
            continue
        content = message["content"]
        if isinstance(content, str):
            return content
        for block in content:
            if block.get("type") == "text":
                return str(block["text"])  # first text block: the customer's own words
    return ""


def _tool_uses(message: MessageParam) -> list[ContentBlock]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [b for b in content if b.get("type") == "tool_use"]


def _price(deps: AgentDeps, *models: str) -> Pricing | None:
    for model in models:
        if model in deps.pricing:
            return deps.pricing[model]
    return None


async def call_model(
    deps: AgentDeps, call: ModelCall, *, stream: bool = False, write: Any = None
) -> ModelResponse:
    """One traced model call. Retries once at graph level for a retryable ModelError, but only
    while nothing has been streamed to the customer yet (a retry would duplicate text)."""

    async def on_text(delta: str) -> None:
        deps.streamed_text = True
        write({"type": "text_delta", "text": delta})

    while True:
        with deps.tracer.span(
            name=call.purpose, kind="generation", input=call.messages, model=call.model
        ) as span:
            try:
                response = await deps.model.complete(call, on_text if stream else None)
            except ModelError as exc:
                span.set_error(str(exc))
                retry = exc.retryable and deps.retries_left > 0 and not deps.streamed_text
                if not retry:
                    raise
                deps.retries_left -= 1
            else:
                price = _price(deps, response.model, call.model)
                span.set_usage(
                    model=response.model,
                    usage=response.usage,
                    cost_usd=cost_of(response.usage, price) if price else None,
                )
                span.set_output(response.content)
                return response
        await asyncio.sleep(GRAPH_RETRY_DELAY_SECONDS)


def _emit_text(deps: AgentDeps, write: Any, text: str) -> None:
    deps.streamed_text = True
    write({"type": "text_delta", "text": text})


def render_transcript(messages: list[MessageParam], max_chars: int = TRANSCRIPT_MAX_CHARS) -> str:
    """Plain-text rendering of a conversation for the summarizer (no tool or thinking blocks,
    so the summarize call needs no tool list and carries no thinking binding)."""
    names: dict[str, str] = {}
    lines: list[str] = []
    for message in messages:
        role, content = message["role"], message["content"]
        if role == "system":
            lines.append(f"[system note] {_text_of(content)}")
        elif role == "user":
            if isinstance(content, str):
                lines.append(f"Customer: {content}")
                continue
            for block in content:
                if block.get("type") == "text":
                    lines.append(f"Customer: {block['text']}")
                elif block.get("type") == "tool_result":
                    status = _result_status(block) or "unknown"
                    name = names.get(block.get("tool_use_id", ""), "tool")
                    lines.append(f"[tool result] {name}: {status}")
        else:
            if isinstance(content, str):
                lines.append(f"Assistant: {content}")
                continue
            for block in content:
                if block.get("type") == "text" and block["text"].strip():
                    lines.append(f"Assistant: {block['text']}")
                elif block.get("type") == "tool_use":
                    names[block["id"]] = block["name"]
                    args = json.dumps(block.get("input", {}), ensure_ascii=False)
                    lines.append(f"[tool call] {block['name']} {args}")
    text = "\n".join(lines)
    return text[-max_chars:]


def _result_status(block: ContentBlock) -> str | None:
    content = block.get("content")
    if isinstance(content, list):
        content = _text_of(content)
    try:
        parsed = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return None
    return str(parsed.get("status")) if isinstance(parsed, dict) and "status" in parsed else None


def irreversible_failure_streak(messages: list[MessageParam]) -> int:
    """Trailing number of irreversible-tool calls that came back `error` with no non-error
    irreversible result after them, over the whole conversation (history plus this turn)."""
    names: dict[str, str] = {}
    streak = 0
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use":
                names[block["id"]] = block["name"]
            elif block.get("type") == "tool_result":
                name = names.get(block.get("tool_use_id", ""))
                if name not in {t.value for t in IRREVERSIBLE_TOOLS}:
                    continue
                streak = streak + 1 if _result_status(block) == ToolStatus.ERROR.value else 0
    return streak


def _result_block(tool_use_id: str, result: ToolResult) -> ContentBlock:
    block: ContentBlock = {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": json.dumps(result.model_dump(mode="json"), ensure_ascii=False),
    }
    if result.status is ToolStatus.ERROR:
        block["is_error"] = True
    return block


def _not_run_results(message: MessageParam, why: str) -> list[ContentBlock]:
    result = ToolResult(status=ToolStatus.ERROR, message=why)
    return [_result_block(b["id"], result) for b in _tool_uses(message)]


def _trim_truncated(text: str) -> str:
    """A reply cut off by max_tokens: keep whole sentences and say it was cut short."""
    cut = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
    if text.rstrip()[-1:] in ".!?":
        return text.rstrip() + TRUNCATED_SUFFIX
    return (text[: cut + 1] if cut > 0 else text.rstrip()) + TRUNCATED_SUFFIX


def _route_schema() -> dict[str, Any]:
    schema = Route.model_json_schema()
    schema.pop("title", None)
    schema["additionalProperties"] = False
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
    return schema


# --- nodes -------------------------------------------------------------------


async def route_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    """Advisory classification; any failure leaves the intent unknown and resolution goes on."""
    deps = runtime.context
    text = latest_customer_text(state["messages"])
    previous = ""
    for message in reversed(state["messages"]):
        if message["role"] == "assistant":
            previous = _text_of(message["content"]).strip()
            if previous:
                break
    content = f"Assistant's previous message: {previous}\n\nCustomer: {text}" if previous else text
    call = ModelCall(
        purpose="route",
        model=deps.router_model,
        system=ROUTER_SYSTEM,
        messages=[{"role": "user", "content": content}],
        max_tokens=deps.router_max_tokens,
        effort=deps.router_effort,  # type: ignore[arg-type]
        output_schema=_route_schema(),
    )
    update: dict[str, Any] = {"intent": None, "handoff_reason": None}
    try:
        response = await call_model(deps, call)
    except Exception:
        return update
    update["usage"] = [(response.model, response.usage)]
    try:
        route = Route.model_validate_json(response.text)
    except ValueError:
        return update
    update["intent"] = route.intent
    if route.wants_human or route.intent == "human_handoff":
        update["handoff_reason"] = HANDOFF_CUSTOMER
    return update


def after_route(state: AgentState) -> str:
    return "handoff" if state["handoff_reason"] else "resolve"


def _absorb(response: ModelResponse, deps: AgentDeps, write: Any) -> dict[str, Any]:
    """Turn a resolve response into a state update, keeping the transcript valid."""
    update: dict[str, Any] = {
        "usage": [(response.model, response.usage)],
        "stop_reason": response.stop_reason,
    }
    if response.stop_reason == "refusal":
        # Partial refusal content is not replayable; store a plain safe reply instead.
        _emit_text(deps, write, REFUSAL_REPLY)
        update["messages"] = [{"role": "assistant", "content": [_text(REFUSAL_REPLY)]}]
        update["final_text"] = REFUSAL_REPLY
        return update
    content = response.content
    if not content:  # an empty assistant message cannot be replayed
        content = [_text(STEP_CAP_REPLY)]
        _emit_text(deps, write, STEP_CAP_REPLY)
    text = response.text
    if response.stop_reason == "max_tokens" and not response.tool_uses and text:
        text = _trim_truncated(text)
    update["messages"] = [{"role": "assistant", "content": content}]
    update["final_text"] = text if response.content else STEP_CAP_REPLY
    return update


def _text(text: str) -> ContentBlock:
    return {"type": "text", "text": text}


async def resolve_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    write = get_stream_writer()
    call = ResolveCall(
        purpose="resolve",
        model=deps.resolver_model,
        system=RESOLVER_SYSTEM,
        messages=state["messages"],
        tools=deps.tool_defs,
        max_tokens=deps.resolver_max_tokens,
        effort=deps.resolver_effort,  # type: ignore[arg-type]
    )
    try:
        response = await call_model(deps, call, stream=True, write=write)
    except ModelError as exc:
        return {"error": str(exc), "stop_reason": "error"}
    update = _absorb(response, deps, write)
    update["steps"] = state["steps"] + 1
    return update


def after_resolve(state: AgentState, runtime: Runtime[AgentDeps]) -> str:
    stop = state["stop_reason"]
    if state["error"] or stop == "refusal":
        return END
    if _tool_uses(state["messages"][-1]):
        return "tools"  # answered even when truncated or over the cap, see tools_node
    if stop == "pause_turn" and state["steps"] < runtime.context.max_steps:
        return "resolve"
    return END


async def _execute(
    deps: AgentDeps, write: Any, block: ContentBlock
) -> ToolCallRecord:  # never raises
    name, tool_use_id = str(block["name"]), str(block["id"])
    raw = block.get("input")
    arguments: dict[str, Any] = raw if isinstance(raw, dict) else {}
    write({"type": "tool_started", "tool_use_id": tool_use_id, "name": name})
    with deps.tracer.span(name=name, kind="tool", input=arguments) as span:
        started = utcnow()
        try:
            record = await deps.tools.execute(name, tool_use_id, arguments, deps.tool_ctx)
        except Exception:
            record = ToolCallRecord(
                tool_use_id=tool_use_id,
                name=name,
                arguments=arguments,
                result=ToolResult(
                    status=ToolStatus.ERROR,
                    message="The tool failed unexpectedly. Nothing was changed.",
                ),
                attempts=1,
                started_at=started,
                latency_ms=0.0,
            )
        span.set_output(record.result.model_dump(mode="json"))
        if record.result.status is ToolStatus.ERROR:
            span.set_error(record.result.message)
    write(
        {
            "type": "tool_finished",
            "tool_use_id": tool_use_id,
            "name": name,
            "status": record.result.status.value,
            "attempts": record.attempts,
        }
    )
    return record


async def tools_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    """Answer every tool_use of the last assistant message with one tool_result message.

    Calls run in the model's order, one at a time: stateful guardrails (verify, then act) must
    see them in that order. A truncated message (max_tokens) is never executed."""
    deps = runtime.context
    write = get_stream_writer()
    last = state["messages"][-1]
    if state["stop_reason"] == "max_tokens":
        results = _not_run_results(
            last,
            "Not run: your reply was cut off before this call was complete. Nothing was "
            "changed. Try again with a shorter call, or hand off to a human.",
        )
        return {"messages": [{"role": "user", "content": results}]}
    records = [await _execute(deps, write, b) for b in _tool_uses(last)]
    results = [_result_block(r.tool_use_id, r.result) for r in records]
    return {"messages": [{"role": "user", "content": results}], "tool_calls": records}


def after_tools(state: AgentState, runtime: Runtime[AgentDeps]) -> str:
    if irreversible_failure_streak(state["messages"]) >= AUTO_ESCALATE_AFTER_FAILURES:
        return "handoff_tool_failure"
    if state["steps"] >= runtime.context.max_steps:
        return "finalize"
    return "resolve"


async def mark_tool_failure(state: AgentState) -> dict[str, Any]:
    return {"handoff_reason": HANDOFF_TOOL_FAILURE}


async def finalize_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    """Step cap reached: one last resolve call that cannot call tools."""
    deps = runtime.context
    write = get_stream_writer()
    call = ResolveCall(
        purpose="resolve",
        model=deps.resolver_model,
        system=RESOLVER_SYSTEM,
        messages=state["messages"],
        tools=deps.tool_defs,
        tool_choice={"type": "none"},
        max_tokens=deps.resolver_max_tokens,
        effort=deps.resolver_effort,  # type: ignore[arg-type]
    )
    try:
        response = await call_model(deps, call, stream=True, write=write)
    except ModelError as exc:
        return {"error": str(exc), "stop_reason": "error"}
    update = _absorb(response, deps, write)
    if response.stop_reason != "refusal" and response.tool_uses:
        # The model called a tool anyway: answer it as not run and end with a safe reply.
        assistant = update["messages"][0]
        update["messages"] = [
            assistant,
            {
                "role": "user",
                "content": _not_run_results(assistant, "Not run: the step budget is used up."),
            },
            {"role": "assistant", "content": [_text(STEP_CAP_REPLY)]},
        ]
        update["final_text"] = STEP_CAP_REPLY
        _emit_text(deps, write, STEP_CAP_REPLY)
    return update


async def _summarize(deps: AgentDeps, messages: list[MessageParam], reason: str) -> str:
    focus = (
        "The customer asked for a human agent."
        if reason == HANDOFF_CUSTOMER
        else "An action on the customer's order failed repeatedly, so the case goes to a human."
    )
    call = ModelCall(
        purpose="summarize",
        model=deps.router_model,
        system=SUMMARIZER_SYSTEM,
        messages=[
            {
                "role": "user",
                "content": f"Conversation:\n{render_transcript(messages)}\n\n{focus} "
                "Write the hand-off note.",
            }
        ],
        max_tokens=deps.router_max_tokens,
        effort=deps.router_effort,  # type: ignore[arg-type]
    )
    try:
        text = (await call_model(deps, call)).text.strip()
    except Exception:
        text = ""
    if len(text) < 10:
        latest = latest_customer_text(messages)[:600]
        text = f"{focus} Summary unavailable. Latest customer message: {latest}"
    return text[:SUMMARY_MAX_CHARS]


async def handoff_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    """Escalate through the tool (so it is recorded like any other), then tell the customer.

    No resolver call. If the escalate tool fails, nothing is claimed: control goes back to the
    resolver (customer asked) or to the final no-tools call (tools kept failing)."""
    deps = runtime.context
    write = get_stream_writer()
    reason = state["handoff_reason"] or HANDOFF_CUSTOMER
    summary = await _summarize(deps, state["messages"], reason)
    block: ContentBlock = {
        "type": "tool_use",
        "id": f"handoff_{len(state['tool_calls']) + 1}",
        "name": ToolName.ESCALATE_TO_HUMAN.value,
        "input": {"reason": reason, "summary": summary, "priority": "normal"},
    }
    record = await _execute(deps, write, block)
    update: dict[str, Any] = {
        "tool_calls": [record],
        "usage": [],
        "handoff_reason": None,
        "stop_reason": "handoff",
    }
    if record.result.ok and deps.tool_ctx.escalation_id:
        reply = HANDOFF_REPLY if reason == HANDOFF_CUSTOMER else TOOL_FAILURE_HANDOFF_REPLY
        _emit_text(deps, write, reply)
        update["messages"] = [{"role": "assistant", "content": [_text(reply)]}]
        update["final_text"] = reply
    else:
        update["stop_reason"] = "handoff_failed"
        update["handoff_reason"] = f"failed:{reason}"
    return update


def after_handoff(state: AgentState) -> str:
    reason = state["handoff_reason"]
    if reason is None:
        return END
    return "finalize" if reason == f"failed:{HANDOFF_TOOL_FAILURE}" else "resolve"


def build_graph() -> Any:
    graph = StateGraph(AgentState, context_schema=AgentDeps)
    graph.add_node("route", route_node)
    graph.add_node("resolve", resolve_node)
    graph.add_node("tools", tools_node)
    graph.add_node("finalize", finalize_node)
    graph.add_node("mark_tool_failure", mark_tool_failure)
    graph.add_node("handoff", handoff_node)
    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", after_route, ["handoff", "resolve"])
    graph.add_conditional_edges("resolve", after_resolve, ["tools", "resolve", END])
    graph.add_conditional_edges(
        "tools",
        after_tools,
        {
            "handoff_tool_failure": "mark_tool_failure",
            "finalize": "finalize",
            "resolve": "resolve",
        },
    )
    graph.add_edge("mark_tool_failure", "handoff")
    graph.add_conditional_edges("handoff", after_handoff, ["resolve", "finalize", END])
    graph.add_edge("finalize", END)
    return graph.compile()
