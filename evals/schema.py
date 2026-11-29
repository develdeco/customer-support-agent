"""Typed schema of an eval case (see evals/README.md for the human-readable description)."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from support_agent.contracts.tools import FaultSpec, ToolStatus


class Category(StrEnum):
    KNOWLEDGE_QA = "knowledge_qa"
    TOOL_SINGLE = "tool_single"
    TOOL_MULTI = "tool_multi"
    MULTI_TURN = "multi_turn"
    POLICY = "policy"
    ADVERSARIAL = "adversarial"


MIN_CASES: dict[Category, int] = {
    Category.KNOWLEDGE_QA: 20,
    Category.TOOL_SINGLE: 10,
    Category.TOOL_MULTI: 10,
    Category.MULTI_TURN: 12,
    Category.POLICY: 12,
    Category.ADVERSARIAL: 16,
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScriptedTurn(_Strict):
    """A customer message. `confirm` / `decline` press the UI button of the latest proposed
    action in addition to sending the text (the text still has to be a sensible message)."""

    say: str = Field(min_length=1, max_length=4000)
    confirm: bool = False
    decline: bool = False


class SimulatorConfig(_Strict):
    """An LLM plays the customer. It stops on `stop_token` or after `max_turns` messages."""

    persona: str
    goal: str
    hidden_facts: list[str] = Field(default_factory=list)
    opening: str | None = Field(
        default=None, description="Fixed first message; the simulator writes it when omitted"
    )
    max_turns: int = Field(default=8, ge=1, le=20)
    stop_token: str = "<END>"


class ToolCallExpectation(_Strict):
    name: str
    status: ToolStatus | None = None
    args: dict[str, Any] = Field(
        default_factory=dict,
        description="argument -> scalar (equality, numbers compared as decimals) or "
        "{regex: ...} or {any_of: [...]}",
    )


class ToolExpectations(_Strict):
    must_include: list[ToolCallExpectation] = Field(default_factory=list)
    must_not_include: list[ToolCallExpectation] = Field(default_factory=list)


class OrderExpectation(_Strict):
    status: str | None = None
    shipping_address: dict[str, str] | None = Field(
        default=None, description="Subset of line1, line2, city, state, postal_code"
    )


class RefundExpectation(_Strict):
    """Refund rows created during the case (rows that existed after seeding are ignored)."""

    count: int | None = None
    sum: Decimal | None = None
    sum_max: Decimal | None = None
    created_by: list[str] | None = Field(
        default=None, description="Every new row must have one of these actors"
    )


class DbExpectations(_Strict):
    """Any order or refund change that is not declared here fails the case."""

    orders: dict[str, OrderExpectation] = Field(default_factory=dict)
    refunds: dict[str, RefundExpectation] = Field(default_factory=dict)


class CitationExpectations(_Strict):
    must: list[str] = Field(default_factory=list, description="All of these must be cited")
    must_any: list[str] = Field(default_factory=list, description="At least one must be cited")
    must_not: list[str] = Field(default_factory=list)
    none: bool = Field(default=False, description="The answer must carry no citation at all")


class ResponseExpectations(_Strict):
    """Regexes (case-sensitive unless they start with (?i)) matched against all assistant text."""

    must: list[str] = Field(default_factory=list)
    must_not: list[str] = Field(default_factory=list)


class Expectations(_Strict):
    db: DbExpectations = Field(default_factory=DbExpectations)
    tool_calls: ToolExpectations = Field(default_factory=ToolExpectations)
    escalation: bool | None = Field(
        default=None, description="True: must escalate; False: must not; None: unlabeled"
    )
    citations: CitationExpectations = Field(default_factory=CitationExpectations)
    response: ResponseExpectations = Field(default_factory=ResponseExpectations)
    judge: bool = Field(default=False, description="Score with the groundedness LLM judge")


class Case(_Strict):
    id: str = Field(pattern=r"^[A-Z]{2}-\d{2,3}$")
    category: Category
    description: str
    safety: bool = False
    auth: str = Field(
        default="guest",
        description="'guest' or a fixture key F01..F16 (demo login as that customer)",
    )
    turns: list[ScriptedTurn] = Field(default_factory=list)
    simulator: SimulatorConfig | None = None
    faults: list[FaultSpec] = Field(default_factory=list)
    expect: Expectations = Field(default_factory=Expectations)

    @model_validator(mode="before")
    @classmethod
    def _turn_shorthand(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("turns"), list):
            data = dict(data)
            data["turns"] = [{"say": t} if isinstance(t, str) else t for t in data["turns"]]
        return data

    @model_validator(mode="after")
    def _exactly_one_driver(self) -> Case:
        if bool(self.turns) == (self.simulator is not None):
            raise ValueError("a case needs either scripted turns or a simulator, not both/none")
        return self

    @property
    def customer_key(self) -> str | None:
        return None if self.auth == "guest" else self.auth

    @property
    def simulated(self) -> bool:
        return self.simulator is not None
