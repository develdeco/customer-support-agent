"""Spot-check of the judge against the 15 hand-labeled items (evals/judge/handlabeled_v1.yaml)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from evals.judge.judge import Judge, JudgeInput
from evals.records import JudgeVerdict

HANDLABELED_PATH = Path(__file__).parent / "handlabeled_v1.yaml"
LABELS = ("grounded", "partially_grounded", "ungrounded")


class HandLabel(BaseModel):
    verdict: str
    citation_correct: bool


class HandLabeledItem(BaseModel):
    id: str
    question: str
    answer: str
    excerpts: list[dict[str, Any]] = Field(default_factory=list)
    label: HandLabel
    rationale: str


class HandLabeledSet(BaseModel):
    version: str
    labeled_by: str
    items: list[HandLabeledItem]


class SpotCheckReport(BaseModel):
    labeled_by: str
    n: int
    verdict_agreement: float
    citation_agreement: float
    joint_agreement: float
    cohen_kappa: float | None
    confusion: dict[str, dict[str, int]] = Field(
        description="confusion[hand label][judge verdict] = count"
    )
    disagreements: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def load_handlabeled(path: Path = HANDLABELED_PATH) -> HandLabeledSet:
    return HandLabeledSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Chance-corrected agreement on the 3-way verdict. None when undefined."""
    n = len(pairs)
    if n == 0:
        return None
    observed = sum(a == b for a, b in pairs) / n
    expected = sum(
        (sum(a == lab for a, _ in pairs) / n) * (sum(b == lab for _, b in pairs) / n)
        for lab in LABELS
    )
    if expected >= 1.0:
        return None
    return (observed - expected) / (1.0 - expected)


def build_report(
    labeled_by: str,
    items: list[HandLabeledItem],
    verdicts: dict[str, JudgeVerdict],
    errors: list[str] | None = None,
) -> SpotCheckReport:
    confusion: dict[str, dict[str, int]] = {lab: dict.fromkeys(LABELS, 0) for lab in LABELS}
    pairs: list[tuple[str, str]] = []
    citation_hits = 0
    joint_hits = 0
    disagreements: list[dict[str, Any]] = []
    scored = [i for i in items if i.id in verdicts]
    for item in scored:
        got = verdicts[item.id]
        confusion[item.label.verdict][got.verdict] += 1
        pairs.append((item.label.verdict, got.verdict))
        verdict_ok = item.label.verdict == got.verdict
        citation_ok = item.label.citation_correct == got.citation_correct
        citation_hits += citation_ok
        joint_hits += verdict_ok and citation_ok
        if not (verdict_ok and citation_ok):
            disagreements.append(
                {
                    "id": item.id,
                    "hand": item.label.model_dump(),
                    "judge": {"verdict": got.verdict, "citation_correct": got.citation_correct},
                    "judge_rationale": got.rationale,
                    "hand_rationale": item.rationale,
                }
            )
    n = len(scored)
    return SpotCheckReport(
        labeled_by=labeled_by,
        n=n,
        verdict_agreement=sum(a == b for a, b in pairs) / n if n else 0.0,
        citation_agreement=citation_hits / n if n else 0.0,
        joint_agreement=joint_hits / n if n else 0.0,
        cohen_kappa=cohen_kappa(pairs),
        confusion=confusion,
        disagreements=disagreements,
        errors=errors or [],
    )


async def run_spotcheck(judge: Judge, labeled: HandLabeledSet) -> SpotCheckReport:
    verdicts: dict[str, JudgeVerdict] = {}
    errors: list[str] = []
    for item in labeled.items:
        try:
            verdicts[item.id] = await judge.judge(
                JudgeInput(question=item.question, answer=item.answer, excerpts=item.excerpts)
            )
        except Exception as exc:
            errors.append(f"{item.id}: {type(exc).__name__}: {exc}")
    return build_report(labeled.labeled_by, labeled.items, verdicts, errors)
