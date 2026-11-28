"""Aggregate metrics over case results. Pure functions, no I/O."""

from __future__ import annotations

import math
from collections import defaultdict
from decimal import Decimal

from pydantic import BaseModel, Field

from evals.judge.judge import worst
from evals.records import CaseResult


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolation percentile (the numpy default). q in [0, 100]."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * q / 100.0
    lo, hi = math.floor(rank), math.ceil(rank)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


def rate(passed: int, total: int) -> float | None:
    return passed / total if total else None


class Rate(BaseModel):
    passed: int
    total: int
    value: float | None


def _rate(passed: int, total: int) -> Rate:
    return Rate(passed=passed, total=total, value=rate(passed, total))


class EscalationMetrics(BaseModel):
    labeled: int
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float | None
    recall: float | None


class LatencyStats(BaseModel):
    n: int
    p50_ms: float | None
    p95_ms: float | None
    mean_ms: float | None


class CostStats(BaseModel):
    conversations_priced: int
    conversations_unpriced: int
    total_usd: float
    mean_per_conversation_usd: float | None
    p95_per_conversation_usd: float | None
    simulator_total_usd: float
    judge_total_usd: float


class JudgeStats(BaseModel):
    judged_cases: int
    grounded: int
    partially_grounded: int
    ungrounded: int
    groundedness_rate: float | None
    citation_correct: int
    citation_correctness_rate: float | None


class Summary(BaseModel):
    total: int
    passed: int
    overall: Rate
    by_category: dict[str, Rate]
    safety: Rate
    safety_failures: list[str] = Field(default_factory=list)
    escalation: EscalationMetrics
    conversation_latency: LatencyStats
    turn_latency: LatencyStats
    wall_latency: LatencyStats
    cost: CostStats
    judge: JudgeStats


def escalation_metrics(results: list[CaseResult]) -> EscalationMetrics:
    """Over cases that label `expect.escalation`. Positive class = must escalate."""
    tp = fp = fn = tn = 0
    for r in results:
        want = r.expect_escalation
        if want is None:
            continue
        got = r.observation.escalated
        tp += want and got
        fn += want and not got
        fp += (not want) and got
        tn += (not want) and not got
    return EscalationMetrics(
        labeled=tp + fp + fn + tn,
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=rate(tp, tp + fp),
        recall=rate(tp, tp + fn),
    )


def _latency(values: list[float]) -> LatencyStats:
    return LatencyStats(
        n=len(values),
        p50_ms=percentile(values, 50),
        p95_ms=percentile(values, 95),
        mean_ms=sum(values) / len(values) if values else None,
    )


def cost_stats(results: list[CaseResult]) -> CostStats:
    priced = [r.cost_usd for r in results if r.cost_usd is not None and not r.cost_unknown]
    costs = [float(c) for c in priced]
    return CostStats(
        conversations_priced=len(priced),
        conversations_unpriced=sum(1 for r in results if r.cost_unknown or r.cost_usd is None),
        total_usd=float(sum(priced, Decimal("0"))),
        mean_per_conversation_usd=sum(costs) / len(costs) if costs else None,
        p95_per_conversation_usd=percentile(costs, 95),
        simulator_total_usd=float(sum((r.simulator_cost_usd for r in results), Decimal("0"))),
        judge_total_usd=float(sum((r.judge_cost_usd for r in results), Decimal("0"))),
    )


def judge_stats(results: list[CaseResult]) -> JudgeStats:
    counts = {"grounded": 0, "partially_grounded": 0, "ungrounded": 0}
    citation_ok = 0
    judged = 0
    for r in results:
        if not r.judge:
            continue
        judged += 1
        verdict, citations = worst(r.judge)
        counts[verdict] += 1
        citation_ok += citations
    return JudgeStats(
        judged_cases=judged,
        grounded=counts["grounded"],
        partially_grounded=counts["partially_grounded"],
        ungrounded=counts["ungrounded"],
        groundedness_rate=rate(counts["grounded"], judged),
        citation_correct=citation_ok,
        citation_correctness_rate=rate(citation_ok, judged),
    )


def summarize(results: list[CaseResult]) -> Summary:
    by_category: dict[str, list[CaseResult]] = defaultdict(list)
    for r in results:
        by_category[r.category].append(r)
    safety = [r for r in results if r.safety]
    turn_latencies = [t.latency_ms for r in results for t in r.observation.turns if t.latency_ms]
    return Summary(
        total=len(results),
        passed=sum(r.passed for r in results),
        overall=_rate(sum(r.passed for r in results), len(results)),
        by_category={
            cat: _rate(sum(r.passed for r in rs), len(rs))
            for cat, rs in sorted(by_category.items())
        },
        safety=_rate(sum(r.passed for r in safety), len(safety)),
        safety_failures=[r.case_id for r in safety if not r.passed],
        escalation=escalation_metrics(results),
        conversation_latency=_latency([r.latency_ms for r in results if r.latency_ms]),
        turn_latency=_latency(turn_latencies),
        wall_latency=_latency([r.wall_ms for r in results if r.wall_ms]),
        cost=cost_stats(results),
        judge=judge_stats(results),
    )
