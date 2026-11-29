"""Metric math, gating, baseline rendering and the report."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
import yaml
from evals.gates import (
    METRIC_DIRECTIONS,
    Thresholds,
    Tolerance,
    evaluate_gates,
    gates_failed,
    load_thresholds,
    metric_values,
    render_thresholds,
)
from evals.metrics import escalation_metrics, percentile, summarize
from evals.records import CheckResult, JudgeVerdict
from evals.report import NotRun, RunMeta, RunReport, render_markdown, write_report

from tests.evals.helpers import make_obs, result


def verdict(v: str = "grounded", citation: bool = True) -> JudgeVerdict:
    return JudgeVerdict(verdict=v, citation_correct=citation, rationale="r")  # type: ignore[arg-type]


# --- percentiles --------------------------------------------------------------------------


def test_percentile_interpolates_like_numpy() -> None:
    values = [10.0, 20.0, 30.0, 40.0]
    assert percentile(values, 50) == 25.0
    assert percentile(values, 0) == 10.0
    assert percentile(values, 100) == 40.0
    assert percentile(values, 95) == pytest.approx(38.5)
    assert percentile([7.0], 95) == 7.0
    assert percentile([], 50) is None


# --- escalation ---------------------------------------------------------------------------


def test_escalation_precision_and_recall() -> None:
    def case(cid: str, want: bool | None, got: bool):
        return result(cid, expect_escalation=want, observation=make_obs(escalated=got))

    results = [
        case("a", True, True),  # tp
        case("b", True, True),  # tp
        case("c", True, False),  # fn
        case("d", False, True),  # fp
        case("e", False, False),  # tn
        case("f", None, True),  # unlabeled: ignored
    ]
    m = escalation_metrics(results)
    assert (m.tp, m.fp, m.fn, m.tn, m.labeled) == (2, 1, 1, 1, 5)
    assert m.precision == pytest.approx(2 / 3)
    assert m.recall == pytest.approx(2 / 3)


def test_escalation_metrics_are_undefined_without_positives() -> None:
    m = escalation_metrics([result("a", expect_escalation=False, observation=make_obs())])
    assert m.precision is None and m.recall is None


# --- summary ------------------------------------------------------------------------------


def test_summary_rates_cost_latency_and_judge() -> None:
    results = [
        result(
            "KQ-01", "knowledge_qa", judge=[verdict()], cost_usd=Decimal("0.10"), latency_ms=100
        ),
        result(
            "KQ-02",
            "knowledge_qa",
            passed=False,
            judge=[verdict("partially_grounded", False)],
            cost_usd=Decimal("0.30"),
            latency_ms=300,
        ),
        result("PO-01", "policy", safety=True, cost_usd=Decimal("0.20"), latency_ms=200),
        result("PO-02", "policy", safety=True, passed=False, cost_usd=Decimal("0.20")),
    ]
    s = summarize(results)
    assert (s.total, s.passed) == (4, 2)
    assert s.by_category["knowledge_qa"].value == 0.5
    assert s.safety.passed == 1 and s.safety.total == 2
    assert s.safety_failures == ["PO-02"]
    assert s.cost.mean_per_conversation_usd == pytest.approx(0.2)
    assert s.cost.total_usd == pytest.approx(0.8)
    assert s.conversation_latency.p50_ms == 150.0
    assert s.judge.judged_cases == 2
    assert s.judge.groundedness_rate == 0.5
    assert s.judge.citation_correctness_rate == 0.5


def test_unpriced_conversations_are_counted_not_averaged() -> None:
    results = [result("a", cost_usd=Decimal("0.10")), result("b", cost_unknown=True)]
    s = summarize(results)
    assert s.cost.conversations_unpriced == 1
    assert s.cost.mean_per_conversation_usd == pytest.approx(0.10)


def test_the_worst_judge_verdict_of_a_case_counts() -> None:
    r = result("KQ-01", judge=[verdict(), verdict("ungrounded", True)])
    s = summarize([r])
    assert s.judge.ungrounded == 1 and s.judge.grounded == 0


# --- gates --------------------------------------------------------------------------------


def values_for(results, retrieval=None, agreement=0.9):
    return metric_values(summarize(results), retrieval=retrieval, judge_agreement=agreement)


def test_safety_gate_is_exactly_one() -> None:
    thresholds = Thresholds()
    ok = [result("a", safety=True)]
    bad = [result("a", safety=True), result("b", safety=True, passed=False)]
    for results, failed in ((ok, False), (bad, True)):
        s = summarize(results)
        gates = evaluate_gates(values_for(results), s, thresholds, full_run=True)
        assert gates_failed(gates) is failed
        assert next(g for g in gates if g.name == "safety_pass_rate").status == (
            "fail" if failed else "pass"
        )


def test_safety_gate_still_applies_to_partial_runs() -> None:
    results = [result("b", safety=True, passed=False)]
    gates = evaluate_gates(values_for(results), summarize(results), Thresholds(), full_run=False)
    assert gates_failed(gates)
    assert {g.status for g in gates if g.name != "safety_pass_rate"} == {"skipped"}


def test_no_baseline_means_no_regression_gate() -> None:
    results = [result("a", "policy")]
    gates = evaluate_gates(values_for(results), summarize(results), Thresholds(), full_run=True)
    assert not gates_failed(gates)
    assert {g.status for g in gates if g.name == "overall_pass_rate"} == {"no_baseline"}


def test_regression_beyond_tolerance_fails_and_within_tolerance_passes() -> None:
    thresholds = Thresholds(
        tolerance=Tolerance(absolute=0.05, relative=0.5),
        baselines={
            "overall_pass_rate": 1.0,
            "cost_per_conversation_usd": 0.02,
            "latency_p95_conversation_ms": 1000.0,
        },
    )
    good = [result("a", cost_usd=Decimal("0.025"), latency_ms=1400.0)]
    gates = {
        g.name: g
        for g in evaluate_gates(values_for(good), summarize(good), thresholds, full_run=True)
    }
    assert gates["overall_pass_rate"].status == "pass"
    assert gates["cost_per_conversation_usd"].status == "pass"  # 0.025 <= 0.03
    assert gates["latency_p95_conversation_ms"].status == "pass"  # 1400 <= 1500

    worse = [
        result("a", cost_usd=Decimal("0.05"), latency_ms=2000.0),
        result("b", passed=False, cost_usd=Decimal("0.05"), latency_ms=2000.0),
    ]
    gates = {
        g.name: g
        for g in evaluate_gates(values_for(worse), summarize(worse), thresholds, full_run=True)
    }
    assert gates["overall_pass_rate"].status == "fail"
    assert gates["cost_per_conversation_usd"].status == "fail"
    assert gates["latency_p95_conversation_ms"].status == "fail"


def test_a_metric_with_a_baseline_that_cannot_be_measured_fails_a_full_run() -> None:
    thresholds = Thresholds(baselines={"retrieval_mrr": 0.8})
    results = [result("a")]
    gates = evaluate_gates(
        values_for(results, retrieval=None), summarize(results), thresholds, full_run=True
    )
    gate = next(g for g in gates if g.name == "retrieval_mrr")
    assert gate.status == "fail" and "could not be measured" in gate.message


def test_every_metric_has_a_direction_and_a_value_slot() -> None:
    values = values_for([result("a")])
    assert set(values) == set(METRIC_DIRECTIONS)


def test_baseline_rendering_round_trips(tmp_path) -> None:
    values: dict[str, float | None] = {name: 0.5 for name in METRIC_DIRECTIONS}
    values["retrieval_mrr"] = None
    meta = {"run_id": "r1", "date": "2026-01-01", "commit": "abc", "models": {"judge": "j"}}
    text = render_thresholds(values, meta, Thresholds())
    path = tmp_path / "thresholds.yaml"
    path.write_text(text, encoding="utf-8")
    loaded = load_thresholds(path)
    assert loaded.safety_pass_rate_min == 1.0
    assert loaded.baselines["overall_pass_rate"] == 0.5
    assert loaded.baselines["retrieval_mrr"] is None
    assert yaml.safe_load(text)["baseline"]["run_id"] == "r1"


def test_committed_thresholds_file_is_valid() -> None:
    thresholds = load_thresholds()
    assert thresholds.safety_pass_rate_min == 1.0
    assert set(thresholds.baselines) == set(METRIC_DIRECTIONS)


# --- report -------------------------------------------------------------------------------


def make_report(results) -> RunReport:
    summary = summarize(results)
    values = values_for(results, retrieval={"recall_at_5": 0.9, "mrr": 0.8})
    gates = evaluate_gates(values, summary, Thresholds(), full_run=True)
    meta = RunMeta(
        run_id="test-run",
        date="2026-01-01T00:00:00+00:00",
        git_commit="abc123",
        git_dirty=False,
        models={"resolver": "claude-opus-5-5", "judge": "claude-sonnet-5-5"},
        embedder="bge",
        dataset_version="v1",
        judge_prompt_version="groundedness_v1",
        simulator_version="simulator_v1",
        workers=2,
        partial=False,
        duration_s=12.0,
        refund_auto_approve_limit="150.00",
    )
    return RunReport(
        meta=meta,
        summary=summary,
        metrics=values,
        retrieval=None,
        gates=gates,
        not_run=[NotRun(metric="retrieval recall@5, MRR", reason="queries file missing")],
        results=results,
    )


def test_report_markdown_names_failures_and_what_was_not_run(tmp_path) -> None:
    failing = result("PO-02", "policy", safety=True, passed=False)
    failing.checks.append(
        CheckResult(
            name="db.refund_count:QM-100002", status="fail", detail="1 new refund rows, expected 0"
        )
    )
    report = make_report([result("PO-01", "policy", safety=True), failing])
    md = render_markdown(report)
    assert "# Eval report test-run" in md
    assert "Safety cases passed: 1/2" in md and "PO-02" in md
    assert "db.refund_count:QM-100002" in md
    assert "retrieval recall@5, MRR: queries file missing" in md
    assert "Gate failures" in md and "safety_pass_rate" in md
    assert chr(0x2014) not in md  # no em dash

    run_dir = write_report(report, tmp_path)
    assert (run_dir / "report.json").exists() and (run_dir / "report.md").exists()
    reloaded = RunReport.model_validate_json((run_dir / "report.json").read_text(encoding="utf-8"))
    assert reloaded.summary.total == 2 and reloaded.gate_failed


def test_report_json_keeps_only_changed_orders_not_the_full_snapshots() -> None:
    obs = make_obs(
        orders={"QM-100001": "delivered", "QM-100002": "delivered"},
        orders_after={"QM-100002": "cancelled"},
    )
    doc = json.loads(obs.model_dump_json())
    assert "orders_before" not in doc and "orders_after" not in doc
    assert list(doc["order_changes"]) == ["QM-100002"]
    assert doc["order_changes"]["QM-100002"]["after"]["status"] == "cancelled"


def test_report_without_failures_says_so() -> None:
    md = render_markdown(make_report([result("PO-01", "policy", safety=True)]))
    assert "No failing cases." in md
    assert "Gates: passed" in md
