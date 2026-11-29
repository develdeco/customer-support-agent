"""In-memory stand-ins for the agent's collaborators, coded against the contracts."""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from support_agent.agent.models import FakeChatModel
from support_agent.agent.runner import RunnerDeps, TurnRunner
from support_agent.config import Settings
from support_agent.contracts.agent import AgentEvent, TurnDone, TurnRequest
from support_agent.contracts.commerce import CommerceService
from support_agent.contracts.conversations import (
    Citation,
    Conversation,
    ConversationStatus,
    Escalation,
    Outcome,
    Role,
    StoredMessage,
    TurnRecord,
)
from support_agent.contracts.model import ChatModel, MessageParam
from support_agent.contracts.retrieval import Retriever
from support_agent.contracts.tools import (
    ConfirmationUpdate,
    PendingAction,
    ReplyCheck,
    SessionState,
    ToolCallRecord,
    ToolContext,
    ToolName,
    ToolResult,
    ToolStatus,
    utcnow,
)
from support_agent.observability.tracing import NoopTracer
from support_agent.pricing import load_pricing
from support_agent.tools.definitions import tool_definitions

Handler = Callable[[dict[str, Any], ToolContext], ToolResult | Awaitable[ToolResult]]


class MemoryStore:
    """Just enough of ConversationStore for the runner; `turns` keeps what was persisted."""

    def __init__(self) -> None:
        self.state = SessionState()
        self.messages: list[StoredMessage] = []
        self.turns: list[TurnRecord] = []
        self.status = ConversationStatus.ACTIVE

    async def create_conversation(
        self, *, customer_id: int | None, state: SessionState
    ) -> Conversation:
        raise NotImplementedError

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        now = datetime.now(UTC)
        return Conversation(
            id=conversation_id,
            customer_id=None,
            status=self.status,
            outcome=Outcome.OPEN,
            state=self.state,
            created_at=now,
            updated_at=now,
        )

    async def add_message(
        self,
        conversation_id: str,
        role: Role,
        text: str,
        *,
        citations: list[Citation] | None = None,
        author: str | None = None,
    ) -> StoredMessage:
        message = StoredMessage(
            id=len(self.messages) + 1,
            conversation_id=conversation_id,
            role=role,
            text=text,
            citations=citations or [],
            created_at=datetime.now(UTC),
        )
        self.messages.append(message)
        return message

    async def list_messages(
        self, conversation_id: str, *, after_id: int | None = None
    ) -> list[StoredMessage]:
        return list(self.messages)

    async def load_transcript(self, conversation_id: str) -> list[MessageParam]:
        # Round trip through JSON like the JSONB column does.
        return [m for t in self.turns for m in json.loads(json.dumps(t.transcript))]

    async def save_turn(self, turn: TurnRecord) -> StoredMessage:
        self.turns.append(turn)
        return await self.add_message(
            turn.conversation_id, Role.ASSISTANT, turn.assistant_text, citations=turn.citations
        )

    async def create_escalation(
        self, *, conversation_id: str, reason: str, summary: str, priority: str
    ) -> Escalation:
        raise NotImplementedError

    async def set_status(
        self, conversation_id: str, status: ConversationStatus, *, outcome: Outcome | None = None
    ) -> None:
        self.status = status


class StubEscalator:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    async def escalate(
        self, *, conversation_id: str, reason: str, summary: str, priority: str
    ) -> str:
        self.calls.append({"reason": reason, "summary": summary, "priority": priority})
        return f"esc-{len(self.calls)}"


class StubCommerce:
    async def get_customer(self, customer_id: int) -> None:
        return None


class PassGuard:
    def on_user_message(
        self,
        state: SessionState,
        *,
        text: str,
        message_id: int,
        confirm_action_id: str | None,
        decline_action_id: str | None,
    ) -> ConfirmationUpdate:
        return ConfirmationUpdate()

    def check_reply(
        self,
        draft: str,
        *,
        state: SessionState,
        tool_calls: list[ToolCallRecord],
        customer_email: str | None,
    ) -> ReplyCheck:
        return ReplyCheck(ok=True, final_text=draft)


class ScriptedExecutor:
    """ToolExecutor with per-tool handlers. Unlisted tools answer ok; escalate really escalates
    through ctx.escalator like the production handler does."""

    def __init__(self, handlers: dict[str, Handler] | None = None) -> None:
        self.handlers = handlers or {}
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.fail_escalation = False

    def definitions(self, allowed: frozenset[ToolName] | None = None) -> list[dict[str, Any]]:
        return tool_definitions(allowed)

    async def execute(
        self, name: str, tool_use_id: str, arguments: dict[str, Any], ctx: ToolContext
    ) -> ToolCallRecord:
        self.executed.append((name, arguments))
        started = utcnow()
        handler = self.handlers.get(name)
        if handler is not None:
            out = handler(arguments, ctx)
            result = await out if inspect.isawaitable(out) else out
        elif name == ToolName.ESCALATE_TO_HUMAN.value:
            if self.fail_escalation:
                result = ToolResult(status=ToolStatus.ERROR, message="inbox unavailable")
            else:
                ctx.escalation_id = await ctx.escalator.escalate(
                    conversation_id=ctx.conversation_id,
                    reason=arguments["reason"],
                    summary=arguments["summary"],
                    priority=arguments.get("priority", "normal"),
                )
                result = ToolResult(
                    status=ToolStatus.OK,
                    message="Handed off.",
                    data={"escalation_id": ctx.escalation_id},
                )
        else:
            result = ToolResult(status=ToolStatus.OK, message="ok")
        return ToolCallRecord(
            tool_use_id=tool_use_id,
            name=name,
            arguments=arguments,
            result=result,
            started_at=started,
            latency_ms=1.0,
        )


class Harness:
    """A TurnRunner over in-memory collaborators and a scripted model."""

    def __init__(
        self,
        model: ChatModel,
        executor: ScriptedExecutor | None = None,
        *,
        max_steps: int = 8,
        router_model: str = "claude-haiku-5-5",
        resolver_model: str = "claude-opus-5-5",
        tracer: Any = None,
    ) -> None:
        self.model = model
        self.executor = executor or ScriptedExecutor()
        self.store = MemoryStore()
        self.escalator = StubEscalator()
        self.settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            llm_provider="fake",
            router_model=router_model,
            resolver_model=resolver_model,
            max_agent_steps=max_steps,
            embedder="hash",
            web_dist_dir=Path("does-not-exist"),
        )
        self.runner = TurnRunner(
            RunnerDeps(
                settings=self.settings,
                store=self.store,
                commerce=cast(CommerceService, StubCommerce()),
                retriever=cast(Retriever, object()),
                escalator=self.escalator,
                tools=self.executor,
                guard=PassGuard(),
                model=model,
                tracer=tracer or NoopTracer(),
                pricing=load_pricing(self.settings.pricing_file),
            )
        )

    async def turn(self, text: str, **kwargs: Any) -> list[AgentEvent]:
        request = TurnRequest(conversation_id="c1", text=text, **kwargs)
        return [e async for e in self.runner.run_turn(request)]

    @property
    def fake(self) -> FakeChatModel:
        assert isinstance(self.model, FakeChatModel)
        return self.model


def done(events: list[AgentEvent]) -> TurnDone:
    last = events[-1]
    assert isinstance(last, TurnDone), [e.type for e in events]
    return last


def kinds(events: list[AgentEvent]) -> list[str]:
    return [e.type for e in events]


def route_json(intent: str = "other", wants_human: bool = False) -> list[dict[str, Any]]:
    return [{"type": "text", "text": json.dumps({"intent": intent, "wants_human": wants_human})}]


def propose(action_id: str, tool: ToolName, summary: str) -> PendingAction:
    return PendingAction(
        id=action_id,
        tool=tool,
        arguments={},
        summary=summary,
        proposed_at=utcnow(),
        proposed_after_message_id=0,
    )


def search_result(*article_ids: str) -> ToolResult:
    return ToolResult(
        status=ToolStatus.OK,
        message="excerpts",
        data={
            "relevant": True,
            "results": [
                {"article_id": a, "title": f"Title {a}", "excerpt": "..."} for a in article_ids
            ],
        },
    )


def assert_valid_transcript(messages: list[MessageParam]) -> None:
    """The replay contract: every tool_use answered in the very next user message with exactly
    the same ids, no stray tool_result, and the transcript ends on an assistant message."""
    assert messages and messages[-1]["role"] == "assistant"
    for i, message in enumerate(messages):
        content = message["content"]
        if not isinstance(content, list):
            continue
        if message["role"] == "assistant":
            uses = [b["id"] for b in content if b.get("type") == "tool_use"]
            if uses:
                nxt = messages[i + 1]["content"] if i + 1 < len(messages) else []
                answered = [b["tool_use_id"] for b in nxt if b.get("type") == "tool_result"]
                assert sorted(answered) == sorted(uses), (i, uses, answered)
        elif message["role"] == "user":
            results = [b["tool_use_id"] for b in content if b.get("type") == "tool_result"]
            if results:
                prev = messages[i - 1]["content"]
                used = [b["id"] for b in prev if b.get("type") == "tool_use"]
                assert sorted(results) == sorted(used), (i, used, results)
