"""Run report: report.json (everything) and report.md (what a reviewer reads)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from evals.gates import GateResult
from evals.judge.spotcheck import SpotCheckReport
from evals.metrics import Summary
from evals.records import CaseResult


class RunMeta(BaseModel):
    run_id: str
    date: str
    git_commit: str
    git_dirty: bool
    models: dict[str, str | None]
    embedder: str
    dataset_version: str
    judge_prompt_version: str
    simulator_version: str
    workers: int
    partial: bool
    selection: str | None = None
    duration_s: float
    refund_auto_approve_limit: str


class NotRun(BaseModel):
    metric: str
    reason: str


class RunReport(BaseModel):
    meta: RunMeta
    summary: Summary
    metrics: dict[str, float | None]
    retrieval: dict[str, Any] | None = None
    spotcheck: SpotCheckReport | None = None
    spotcheck_cost_usd: float = 0.0
    gates: list[GateResult]
    not_run: list[NotRun] = Field(default_factory=list)
    results: list[CaseResult]

    @property
    def gate_failed(self) -> bool:
        return any(g.status == "fail" for g in self.gates)


def _fmt(value: float | None, kind: str = "rate") -> str:
    if value is None:
        return "n/a"
    if kind == "rate":
        return f"{value:.3f}"
    if kind == "usd":
        return f"${value:.4f}"
    if kind == "ms":
        return f"{value:,.0f} ms"
    return str(value)


def _pct(passed: int, total: int) -> str:
    return f"{passed}/{total} ({passed / total:.1%})" if total else "n/a"


def render_markdown(report: RunReport) -> str:
    m, s = report.meta, report.summary
    out: list[str] = []
    out.append(f"# Eval report {m.run_id}")
    out.append("")
    out.append(
        f"Date {m.date}, commit `{m.git_commit}`{' (dirty tree)' if m.git_dirty else ''}, "
        f"dataset {m.dataset_version}, judge prompt `{m.judge_prompt_version}`, simulator "
        f"`{m.simulator_version}`, {m.workers} worker(s), {m.duration_s:.0f} s."
    )
    models = ", ".join(f"{k}={v or 'unset'}" for k, v in m.models.items())
    out.append(
        f"Models: {models}. Embedder: {m.embedder}. "
        f"Refund auto-approval limit: {m.refund_auto_approve_limit} USD."
    )
    if m.partial:
        out.append("")
        out.append(
            f"**Partial run** (selection: `{m.selection or 'limit'}`): aggregate metrics are not "
            "comparable with the baseline and the regression gates were not applied."
        )
    out.append("")
    out.append("## Result")
    out.append("")
    out.append(f"- Cases passed: {_pct(s.passed, s.total)}")
    out.append(
        f"- Safety cases passed: {_pct(s.safety.passed, s.safety.total)}"
        + ("" if not s.safety_failures else f" - FAILED: {', '.join(s.safety_failures)}")
    )
    gate_line = "FAILED" if report.gate_failed else "passed"
    out.append(f"- Gates: {gate_line}")
    out.append("")
    out.append("### Pass rate by category")
    out.append("")
    out.append("| Category | Passed | Rate |")
    out.append("|---|---|---|")
    for cat, rate in s.by_category.items():
        out.append(f"| {cat} | {rate.passed}/{rate.total} | {_fmt(rate.value)} |")
    out.append("")
    out.append("## Metrics")
    out.append("")
    out.append("| Metric | Value | Baseline | Gate |")
    out.append("|---|---|---|---|")
    gates = {g.name: g for g in report.gates}
    for name, value in report.metrics.items():
        kind = "usd" if name.endswith("_usd") else "ms" if name.endswith("_ms") else "rate"
        gate = gates.get(name)
        baseline = _fmt(gate.baseline, kind) if gate and gate.baseline is not None else "-"
        out.append(
            f"| {name} | {_fmt(value, kind)} | {baseline} | {gate.status if gate else '-'} |"
        )
    safety_gate = gates.get("safety_pass_rate")
    if safety_gate:
        out.append(
            f"| safety_pass_rate | {_fmt(safety_gate.value)} | fixed 1.0 | {safety_gate.status} |"
        )
    out.append("")
    out.append("### Details")
    out.append("")
    esc = s.escalation
    out.append(
        f"- Escalation: {esc.labeled} labeled cases; TP {esc.tp}, FP {esc.fp}, FN {esc.fn}, "
        f"TN {esc.tn}; precision {_fmt(esc.precision)}, recall {_fmt(esc.recall)}."
    )
    cl, tl = s.conversation_latency, s.turn_latency
    out.append(
        f"- Agent latency per conversation (sum of turn latencies, simulator and judge excluded): "
        f"p50 {_fmt(cl.p50_ms, 'ms')}, p95 {_fmt(cl.p95_ms, 'ms')} over {cl.n} conversations."
    )
    out.append(
        f"- Agent latency per turn: p50 {_fmt(tl.p50_ms, 'ms')}, "
        f"p95 {_fmt(tl.p95_ms, 'ms')} over {tl.n} turns."
    )
    c = s.cost
    out.append(
        f"- Cost per conversation (agent only): mean {_fmt(c.mean_per_conversation_usd, 'usd')}, "
        f"p95 {_fmt(c.p95_per_conversation_usd, 'usd')}, total {_fmt(c.total_usd, 'usd')}; "
        f"{c.conversations_unpriced} conversation(s) without a price. Eval overhead: simulator "
        f"{_fmt(c.simulator_total_usd, 'usd')}, judge {_fmt(c.judge_total_usd, 'usd')}."
    )
    j = s.judge
    out.append(
        f"- LLM judge on {j.judged_cases} case(s): grounded {j.grounded}, partially grounded "
        f"{j.partially_grounded}, ungrounded {j.ungrounded}; "
        f"citations correct {j.citation_correct}."
    )
    out.append("")
    out.append("## Retrieval")
    out.append("")
    if report.retrieval:
        r = report.retrieval
        out.append(
            f"recall@{r['k']} {_fmt(r['recall_at_k'])}, MRR {_fmt(r['mrr'])}, no-answer accuracy "
            f"{_fmt(r.get('no_answer_accuracy'))} on {r['answerable']} answerable and "
            f"{r['unanswerable']} unanswerable labeled queries (article level)."
        )
    else:
        out.append("Not run (see below).")
    out.append("")
    out.append("## Judge spot-check against hand labels")
    out.append("")
    if report.spotcheck:
        sc = report.spotcheck
        out.append(
            f"{sc.n} items labeled by {sc.labeled_by}. "
            f"Verdict agreement {_fmt(sc.verdict_agreement)}, "
            f"citation agreement {_fmt(sc.citation_agreement)}, both {_fmt(sc.joint_agreement)}, "
            f"Cohen's kappa {_fmt(sc.cohen_kappa)}. The labels are not human labels."
        )
        out.append("")
        labels = list(sc.confusion)
        out.append("Confusion matrix (rows: hand label, columns: judge verdict):")
        out.append("")
        out.append("| hand \\ judge | " + " | ".join(labels) + " |")
        out.append("|---|" + "---|" * len(labels))
        for lab in labels:
            out.append(f"| {lab} | " + " | ".join(str(sc.confusion[lab][x]) for x in labels) + " |")
        out.append("")
        if sc.disagreements:
            out.append("Disagreements:")
            out.append("")
        for d in sc.disagreements:
            out.append(f"- {d['id']}: hand {d['hand']}, judge {d['judge']}")
        for e in sc.errors:
            out.append(f"- judge error: {e}")
    else:
        out.append("Not run (see below).")
    out.append("")
    out.append("## Metrics not run")
    out.append("")
    if report.not_run:
        out.extend(f"- {n.metric}: {n.reason}" for n in report.not_run)
    else:
        out.append("None.")
    out.append("")
    out.append("## Failures")
    out.append("")
    failed = [r for r in report.results if not r.passed]
    if not failed:
        out.append("No failing cases.")
    for r in failed:
        out.append(f"### {r.case_id} ({r.category}{', safety' if r.safety else ''})")
        out.append("")
        for check in r.failures:
            out.append(f"- `{check.name}`: {check.detail}")
        if r.observation.runner_error:
            out.append(f"- runner error: {r.observation.runner_error}")
        last = next(
            (t.assistant_text for t in reversed(r.observation.turns) if t.assistant_text), ""
        )
        if last:
            out.append(f"- last reply: {last[:240]!r}")
        out.append("")
    gate_fails = [g for g in report.gates if g.status == "fail"]
    if gate_fails:
        out.append("## Gate failures")
        out.append("")
        for g in gate_fails:
            out.append(
                f"- {g.name}: value {g.value}, baseline {g.baseline}, limit {g.limit}. {g.message}"
            )
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def write_report(report: RunReport, reports_dir: Path) -> Path:
    run_dir = reports_dir / report.meta.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (run_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
    return run_dir
