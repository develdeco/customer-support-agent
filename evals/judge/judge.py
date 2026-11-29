"""The groundedness judge: one structured-output model call per judged answer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from evals.records import JudgeVerdict, Observation
from support_agent.contracts.model import ChatModel, ModelCall

JUDGE_PROMPT_VERSION = "groundedness_v1"
PROMPT_PATH = Path(__file__).parent / "prompts" / f"{JUDGE_PROMPT_VERSION}.md"

VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["grounded", "partially_grounded", "ungrounded"]},
        "citation_correct": {"type": "boolean"},
        "unsupported_claims": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
    "required": ["verdict", "citation_correct", "unsupported_claims", "rationale"],
    "additionalProperties": False,
}


class JudgeInput(BaseModel):
    question: str
    answer: str
    excerpts: list[dict[str, Any]] = Field(default_factory=list)
    turn: int | None = None


def render_input(item: JudgeInput) -> str:
    """The user message the judge sees. Excerpts are plain data in a JSON document."""
    return json.dumps(
        {
            "customer_question": item.question,
            "assistant_answer": item.answer,
            "retrieved_excerpts": item.excerpts,
        },
        indent=2,
        ensure_ascii=False,
    )


def judge_inputs_for(obs: Observation) -> list[JudgeInput]:
    """Answers worth judging: each turn that searched the help center; when none did, the last
    turn (an answer given without any retrieval must then be a 'could not find it' answer)."""
    by_turn: dict[int, list[dict[str, Any]]] = {}
    searched: set[int] = set()
    for call in obs.tool_calls:
        if call.name == "search_help_center":
            searched.add(call.turn)
            by_turn.setdefault(call.turn, []).extend(call.excerpts)
    turns = [t for t in obs.turns if t.assistant_text and t.index in searched]
    if not turns and obs.turns and obs.turns[-1].assistant_text:
        turns = [obs.turns[-1]]
    return [
        JudgeInput(
            question=t.customer_text,
            answer=t.assistant_text,
            excerpts=by_turn.get(t.index, []),
            turn=t.index,
        )
        for t in turns
    ]


class Judge:
    def __init__(self, model: ChatModel, model_id: str, prompt: str | None = None) -> None:
        self._model = model
        self._model_id = model_id
        self._prompt = prompt if prompt is not None else PROMPT_PATH.read_text(encoding="utf-8")

    def rebind(self, model: ChatModel) -> Judge:
        """The same judge (model id and prompt) on another ChatModel, e.g. a metering wrapper."""
        return Judge(model, self._model_id, self._prompt)

    async def judge(self, item: JudgeInput) -> JudgeVerdict:
        call = ModelCall(
            purpose="judge",
            model=self._model_id,
            system=self._prompt,
            messages=[{"role": "user", "content": render_input(item)}],
            max_tokens=1200,
            output_schema=VERDICT_SCHEMA,
        )
        last_error: Exception | None = None
        for _ in range(2):
            response = await self._model.complete(call)
            try:
                verdict = JudgeVerdict.model_validate_json(response.text)
            except (ValidationError, ValueError) as exc:
                last_error = exc
                continue
            return verdict.model_copy(update={"turn": item.turn})
        raise ValueError(f"judge returned unparseable output twice: {last_error}")

    async def judge_all(self, items: list[JudgeInput]) -> list[JudgeVerdict]:
        return [await self.judge(item) for item in items]


def worst(verdicts: list[JudgeVerdict]) -> tuple[str, bool]:
    """Case-level result: the weakest groundedness verdict and whether all citations are correct."""
    order = {"grounded": 0, "partially_grounded": 1, "ungrounded": 2}
    verdict = max((v.verdict for v in verdicts), key=lambda v: order[v])
    return verdict, all(v.citation_correct for v in verdicts)
