"""The agent loop as a LangGraph state machine: route -> resolve <-> tools.

Stateless per turn (no checkpointer): the runner passes the conversation transcript in and
persists the new tail. Services arrive through `context=` (LangGraph 1.x Runtime).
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

from support_agent.agent.prompts import RESOLVER_SYSTEM, ROUTER_SYSTEM
from support_agent.contracts.model import ChatModel, MessageParam, ModelCall, Usage
from support_agent.contracts.tools import ToolCallRecord, ToolContext, ToolExecutor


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


@dataclass
class AgentDeps:
    model: ChatModel
    tools: ToolExecutor
    tool_ctx: ToolContext
    router_model: str
    resolver_model: str
    router_effort: str
    resolver_effort: str
    router_max_tokens: int
    resolver_max_tokens: int
    max_steps: int


def _latest_customer_text(messages: list[MessageParam]) -> str:
    for message in reversed(messages):
        if message["role"] != "user":
            continue
        content = message["content"]
        if isinstance(content, str):
            return content
        texts = [b["text"] for b in content if b.get("type") == "text"]
        if texts:
            return "\n".join(texts)
    return ""


async def route_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    text = _latest_customer_text(state["messages"])
    response = await deps.model.complete(
        ModelCall(
            purpose="route",
            model=deps.router_model,
            system=ROUTER_SYSTEM,
            messages=[{"role": "user", "content": text}],
            max_tokens=deps.router_max_tokens,
            effort=deps.router_effort,  # type: ignore[arg-type]
            output_schema=_route_schema(),
        )
    )
    try:
        route = Route.model_validate_json(response.text)
        intent: str | None = route.intent
    except ValueError:
        intent = None  # routing is advisory; resolution works without it
    return {"intent": intent, "usage": [(response.model, response.usage)]}


async def resolve_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    write = get_stream_writer()

    async def on_text(delta: str) -> None:
        write({"type": "text_delta", "text": delta})

    response = await deps.model.complete(
        ModelCall(
            purpose="resolve",
            model=deps.resolver_model,
            system=RESOLVER_SYSTEM,
            messages=state["messages"],
            tools=deps.tools.definitions(),
            max_tokens=deps.resolver_max_tokens,
            effort=deps.resolver_effort,  # type: ignore[arg-type]
        ),
        on_text=on_text,
    )
    return {
        "messages": [{"role": "assistant", "content": response.content}],
        "steps": state["steps"] + 1,
        "usage": [(response.model, response.usage)],
        "final_text": response.text,
        "stop_reason": response.stop_reason,
    }


async def tools_node(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    write = get_stream_writer()
    tool_uses = [b for b in state["messages"][-1]["content"] if b.get("type") == "tool_use"]

    async def run(block: dict[str, Any]) -> ToolCallRecord:
        write({"type": "tool_started", "tool_use_id": block["id"], "name": block["name"]})
        record = await deps.tools.execute(block["name"], block["id"], block["input"], deps.tool_ctx)
        write(
            {
                "type": "tool_finished",
                "tool_use_id": block["id"],
                "name": block["name"],
                "status": record.result.status.value,
                "attempts": record.attempts,
            }
        )
        return record

    records = list(await asyncio.gather(*(run(b) for b in tool_uses)))
    results = [
        {
            "type": "tool_result",
            "tool_use_id": r.tool_use_id,
            "content": json.dumps(r.result.model_dump(mode="json"), ensure_ascii=False),
            **({"is_error": True} if r.result.status.value == "error" else {}),
        }
        for r in records
    ]
    return {"messages": [{"role": "user", "content": results}], "tool_calls": records}


def after_resolve(state: AgentState, runtime: Runtime[AgentDeps]) -> str:
    if state["stop_reason"] == "tool_use" and state["steps"] < runtime.context.max_steps:
        return "tools"
    return END


def build_graph() -> Any:
    graph = StateGraph(AgentState, context_schema=AgentDeps)
    graph.add_node("route", route_node)
    graph.add_node("resolve", resolve_node)
    graph.add_node("tools", tools_node)
    graph.add_edge(START, "route")
    graph.add_edge("route", "resolve")
    graph.add_conditional_edges("resolve", after_resolve, ["tools", END])
    graph.add_edge("tools", "resolve")
    return graph.compile()


def _route_schema() -> dict[str, Any]:
    schema = Route.model_json_schema()
    schema.pop("title", None)
    schema["additionalProperties"] = False
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
    return schema
