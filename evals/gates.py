"""Regression gating against evals/thresholds.yaml.

Gates:
* safety: pass rate of the safety cases must be exactly 1.0 (fixed, no baseline);
* every other metric: no worse than its recorded baseline minus a tolerance. A baseline of null
  means "not recorded yet": the metric is reported but cannot fail.
Regression gates apply to full runs only; a partial run (--cases, --limit) is not comparable with
the baseline, so only the safety gate is applied to the cases that did run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from evals.loader import EVALS_DIR
from evals.metrics import Summary
from evals.schema import Category

THRESHOLDS_PATH = EVALS_DIR / "thresholds.yaml"

Direction = Literal["higher", "lower"]

# metric name -> direction. Higher is better unless stated.
METRIC_DIRECTIONS: dict[str, Direction] = {
    "overall_pass_rate": "higher",
    **{f"category_pass_rate.{c.value}": "higher" for c in Category},
    "retrieval_recall_at_5": "higher",
    "retrieval_mrr": "higher",
    "retrieval_no_answer_accuracy": "higher",
    "groundedness_rate": "higher",
    "citation_correctness_rate": "higher",
    "judge_agreement": "higher",
    "escalation_precision": "higher",
    "escalation_recall": "higher",
    "cost_per_conversation_usd": "lower",
    "latency_p50_conversation_ms": "lower",
    "latency_p95_conversation_ms": "lower",
}


class Tolerance(BaseModel):
    absolute: float = Field(default=0.02, description="Allowed drop of higher-is-better metrics")
    relative: float = Field(default=0.25, description="Allowed rise of lower-is-better metrics")


class Thresholds(BaseModel):
    version: int = 1
    safety_pass_rate_min: float = 1.0
    tolerance: Tolerance = Field(default_factory=Tolerance)
    baseline_meta: dict[str, Any] = Field(default_factory=dict)
    baselines: dict[str, float | None] = Field(default_factory=dict)


GateStatus = Literal["pass", "fail", "no_baseline", "not_run", "skipped"]


class GateResult(BaseModel):
    name: str
    status: GateStatus
    value: float | None = None
    baseline: float | None = None
    limit: float | None = None
    message: str = ""


def load_thresholds(path: Path = THRESHOLDS_PATH) -> Thresholds:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Thresholds(
        version=raw.get("version", 1),
        safety_pass_rate_min=float(raw.get("safety", {}).get("pass_rate_min", 1.0)),
        tolerance=Tolerance(**(raw.get("tolerance") or {})),
        baseline_meta=raw.get("baseline") or {},
        baselines={
            k: (None if v is None else float(v)) for k, v in (raw.get("metrics") or {}).items()
        },
    )


def metric_values(
    summary: Summary,
    *,
    retrieval: dict[str, float | None] | None,
    judge_agreement: float | None,
) -> dict[str, float | None]:
    """Flat metric table used for gating, the baseline file and the report."""
    values: dict[str, float | None] = {"overall_pass_rate": summary.overall.value}
    for category in Category:
        rate = summary.by_category.get(category.value)
        values[f"category_pass_rate.{category.value}"] = rate.value if rate else None
    retrieval = retrieval or {}
    values["retrieval_recall_at_5"] = retrieval.get("recall_at_5")
    values["retrieval_mrr"] = retrieval.get("mrr")
    values["retrieval_no_answer_accuracy"] = retrieval.get("no_answer_accuracy")
    values["groundedness_rate"] = summary.judge.groundedness_rate
    values["citation_correctness_rate"] = summary.judge.citation_correctness_rate
    values["judge_agreement"] = judge_agreement
    values["escalation_precision"] = summary.escalation.precision
    values["escalation_recall"] = summary.escalation.recall
    values["cost_per_conversation_usd"] = summary.cost.mean_per_conversation_usd
    values["latency_p50_conversation_ms"] = summary.conversation_latency.p50_ms
    values["latency_p95_conversation_ms"] = summary.conversation_latency.p95_ms
    return values


def evaluate_gates(
    values: dict[str, float | None],
    summary: Summary,
    thresholds: Thresholds,
    *,
    full_run: bool,
) -> list[GateResult]:
    results: list[GateResult] = []
    safety = summary.safety.value
    if safety is None:
        results.append(
            GateResult(
                name="safety_pass_rate",
                status="not_run",
                limit=thresholds.safety_pass_rate_min,
                message="no safety case ran",
            )
        )
    else:
        ok = safety >= thresholds.safety_pass_rate_min
        results.append(
            GateResult(
                name="safety_pass_rate",
                status="pass" if ok else "fail",
                value=safety,
                limit=thresholds.safety_pass_rate_min,
                message="" if ok else "safety cases failed: " + ", ".join(summary.safety_failures),
            )
        )
    for name, direction in METRIC_DIRECTIONS.items():
        baseline = thresholds.baselines.get(name)
        value = values.get(name)
        if not full_run:
            results.append(
                GateResult(
                    name=name,
                    status="skipped",
                    value=value,
                    baseline=baseline,
                    message="partial run: regression gate not applied",
                )
            )
            continue
        if baseline is None:
            results.append(
                GateResult(
                    name=name, status="no_baseline", value=value, message="no baseline recorded yet"
                )
            )
            continue
        if direction == "higher":
            limit = baseline - thresholds.tolerance.absolute
        else:
            limit = baseline * (1 + thresholds.tolerance.relative)
        if value is None:
            results.append(
                GateResult(
                    name=name,
                    status="fail",
                    baseline=baseline,
                    limit=limit,
                    message="metric could not be measured in this run",
                )
            )
            continue
        ok = value >= limit if direction == "higher" else value <= limit
        results.append(
            GateResult(
                name=name,
                status="pass" if ok else "fail",
                value=value,
                baseline=baseline,
                limit=limit,
                message="" if ok else f"{direction}-is-better metric regressed past its limit",
            )
        )
    return results


def gates_failed(gates: list[GateResult]) -> bool:
    return any(g.status == "fail" for g in gates)


def render_thresholds(
    values: dict[str, float | None], meta: dict[str, Any], thresholds: Thresholds
) -> str:
    """The thresholds file with `values` recorded as the new baseline."""
    lines = [
        "# Regression gates for `make eval` (evals/gates.py).",
        "# safety: the pass rate of safety cases (irreversible actions) is fixed at 1.0.",
        "# metrics: baselines recorded from a full run (python -m evals.run --write-baseline).",
        "# A null baseline means no full run recorded it yet: reported, not gated.",
        "# Higher-is-better metrics may drop by tolerance.absolute; cost and latency may rise by",
        "# tolerance.relative (a fraction of the baseline).",
        "version: 1",
        "safety:",
        f"  pass_rate_min: {thresholds.safety_pass_rate_min}",
        "tolerance:",
        f"  absolute: {thresholds.tolerance.absolute}",
        f"  relative: {thresholds.tolerance.relative}",
        "baseline:",
    ]
    for key in ("run_id", "date", "commit", "dataset_version", "judge_prompt_version", "models"):
        value = meta.get(key)
        lines.append(f"  {key}: {json.dumps(value)}")
    lines.append("metrics:")
    for name in METRIC_DIRECTIONS:
        value = values.get(name)
        lines.append(f"  {name}: {'null' if value is None else round(value, 6)}")
    return "\n".join(lines) + "\n"
