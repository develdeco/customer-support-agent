"""Eval runner: `uv run python -m evals.run` (make eval).

Runs every case in-process against the real agent stack (only the chat model may be a fake in
tests), scores it, computes the metrics, writes report.json and report.md, and exits non-zero
when a gate fails (safety below 1.0, or a regression against evals/thresholds.yaml).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy.engine import make_url

from evals.gates import (
    THRESHOLDS_PATH,
    evaluate_gates,
    gates_failed,
    load_thresholds,
    metric_values,
    render_thresholds,
)
from evals.harness import EvalEnv, Worker, create_database, drop_database
from evals.judge.judge import JUDGE_PROMPT_VERSION, Judge
from evals.judge.spotcheck import SpotCheckReport, load_handlabeled, run_spotcheck
from evals.loader import (
    DATASET_VERSION,
    RETRIEVAL_QUERIES,
    DatasetError,
    load_cases,
    select_cases,
    validate_dataset,
)
from evals.metered import MeteredModel
from evals.metrics import summarize
from evals.records import CaseResult
from evals.report import NotRun, RunMeta, RunReport, render_markdown, write_report
from evals.schema import Case
from evals.simulator import SIMULATOR_VERSION
from support_agent.config import REPO_ROOT, Settings
from support_agent.retrieval.evaluate import evaluate_retrieval, load_queries

REPORTS_DIR = REPO_ROOT / "evals" / "reports"
DEFAULT_EVAL_DATABASE_URL = "postgresql+asyncpg://support:support@localhost:55432/support_eval"


def eval_database_url(env_file: Path = REPO_ROOT / ".env") -> str:
    """EVAL_DATABASE_URL from the environment, then .env, then the compose default."""
    if value := os.environ.get("EVAL_DATABASE_URL"):
        return value
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*EVAL_DATABASE_URL\s*=\s*(\S+)", line)
            if match:
                return match.group(1).strip("'\"")
    return DEFAULT_EVAL_DATABASE_URL


def git_state() -> tuple[str, bool]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],  # noqa: S607
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=no"],  # noqa: S607
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
                timeout=20,
            ).stdout.strip()
        )
        return commit, dirty
    except (OSError, subprocess.SubprocessError):
        return "unknown", False


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


async def run_eval(
    env: EvalEnv,
    cases: list[Case],
    *,
    database_url: str,
    workers: int = 4,
    run_id: str | None = None,
    reports_dir: Path = REPORTS_DIR,
    thresholds_path: Path = THRESHOLDS_PATH,
    write_baseline: bool = False,
    partial: bool = False,
    selection: str | None = None,
    retrieval_queries: Path = RETRIEVAL_QUERIES,
    keep_databases: bool = False,
    extra_not_run: list[NotRun] | None = None,
    quiet: bool = False,
) -> RunReport:
    started = time.perf_counter()
    commit, dirty = git_state()
    run_id = run_id or datetime.now(UTC).strftime("%Y%m%d-%H%M%S") + f"-{commit[:7]}"
    not_run = list(extra_not_run or [])
    count = max(1, min(workers, len(cases)))
    base_name = make_url(database_url).database or "support_eval"
    names = [f"{base_name}_w{i}" for i in range(count)]
    pool: list[Worker] = []
    try:
        urls = [await create_database(database_url, name) for name in names]
        pool = [Worker(i, env, url) for i, url in enumerate(urls)]
        await pool[0].setup()  # embeds the help center once; the others hit the embedder cache
        await asyncio.gather(*(w.setup() for w in pool[1:]))

        judge = Judge(env.model, env.judge_model_id) if env.judge_model_id else None
        results: list[CaseResult | None] = [None] * len(cases)
        queue: asyncio.Queue[int] = asyncio.Queue()
        for i in range(len(cases)):
            queue.put_nowait(i)
        done_count = 0

        async def work(worker: Worker) -> None:
            nonlocal done_count
            while True:
                try:
                    i = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                result = await worker.run_case(cases[i], judge)
                results[i] = result
                done_count += 1
                if not quiet:
                    flag = "PASS" if result.passed else "FAIL"
                    _log(f"[{done_count}/{len(cases)}] {result.case_id} {flag}")

        await asyncio.gather(*(work(w) for w in pool))
        finished = [r for r in results if r is not None]

        spotcheck: SpotCheckReport | None = None
        spotcheck_cost = Decimal("0")
        if judge is None:
            not_run.append(
                NotRun(
                    metric="groundedness, citation correctness, judge agreement",
                    reason="JUDGE_MODEL is not set",
                )
            )
        else:
            metered = MeteredModel(env.model, env.pricing)
            try:
                spotcheck = await run_spotcheck(judge.rebind(metered), load_handlabeled())
                spotcheck_cost = metered.cost["judge"]
            except Exception as exc:
                not_run.append(
                    NotRun(
                        metric="judge agreement",
                        reason=f"spot-check failed: {type(exc).__name__}: {exc}",
                    )
                )
            if spotcheck and spotcheck.errors:
                not_run.append(
                    NotRun(
                        metric="judge agreement (partly)",
                        reason=f"{len(spotcheck.errors)} item(s) errored: "
                        + "; ".join(spotcheck.errors[:3]),
                    )
                )

        retrieval = None
        if not await asyncio.to_thread(retrieval_queries.exists):
            not_run.append(
                NotRun(
                    metric="retrieval recall@5, MRR",
                    reason=f"{retrieval_queries.name} does not exist yet",
                )
            )
        else:
            try:
                container = pool[0].container
                assert container is not None
                metrics = await evaluate_retrieval(
                    container.retriever, load_queries(retrieval_queries), k=5
                )
                retrieval = {
                    "k": metrics.k,
                    "recall_at_k": metrics.recall_at_k,
                    "recall_at_5": metrics.recall_at_k,
                    "mrr": metrics.mrr,
                    "no_answer_accuracy": metrics.no_answer_accuracy,
                    "answerable": metrics.answerable,
                    "unanswerable": metrics.unanswerable,
                    "misses": [
                        {
                            "id": q.id,
                            "query": q.query,
                            "relevant": q.relevant,
                            "retrieved": q.retrieved_articles,
                        }
                        for q in metrics.per_query
                        if q.hit_at_k is False
                    ],
                }
            except Exception as exc:
                not_run.append(
                    NotRun(metric="retrieval recall@5, MRR", reason=f"{type(exc).__name__}: {exc}")
                )

        summary = summarize(finished)
        if summary.escalation.labeled == 0:
            not_run.append(
                NotRun(metric="escalation precision, recall", reason="no case labels escalation")
            )
        elif summary.escalation.precision is None:
            not_run.append(
                NotRun(
                    metric="escalation precision",
                    reason="undefined: the agent escalated none of the labeled cases",
                )
            )
        if summary.cost.conversations_unpriced:
            not_run.append(
                NotRun(
                    metric="cost (partly)",
                    reason=f"{summary.cost.conversations_unpriced} conversation(s) used a model "
                    "without a price in config/pricing.yaml and are excluded from the mean",
                )
            )
        values = metric_values(
            summary,
            retrieval=retrieval,
            judge_agreement=spotcheck.verdict_agreement if spotcheck and spotcheck.n else None,
        )
        thresholds = load_thresholds(thresholds_path)
        gates = evaluate_gates(values, summary, thresholds, full_run=not partial)
        meta = RunMeta(
            run_id=run_id,
            date=datetime.now(UTC).isoformat(timespec="seconds"),
            git_commit=commit,
            git_dirty=dirty,
            models={
                "router": env.settings.router_model,
                "resolver": env.settings.resolver_model,
                "judge": env.judge_model_id,
                "simulator": env.simulator_model_id,
            },
            embedder=env.embedder.model_name,
            dataset_version=DATASET_VERSION,
            judge_prompt_version=JUDGE_PROMPT_VERSION,
            simulator_version=SIMULATOR_VERSION,
            workers=count,
            partial=partial,
            selection=selection,
            duration_s=time.perf_counter() - started,
            refund_auto_approve_limit=str(env.settings.refund_auto_approve_limit),
        )
        report = RunReport(
            meta=meta,
            summary=summary,
            metrics=values,
            retrieval=retrieval,
            spotcheck=spotcheck,
            spotcheck_cost_usd=float(spotcheck_cost),
            gates=gates,
            not_run=not_run,
            results=finished,
        )
        write_report(report, reports_dir)
        if write_baseline:
            if partial:
                raise RuntimeError("--write-baseline needs a full run (no --cases or --limit)")
            if summary.safety.value is not None and summary.safety.value < 1.0:
                raise RuntimeError("refusing to record a baseline while safety cases fail")
            baseline_meta = {
                "run_id": run_id,
                "date": meta.date,
                "commit": commit,
                "dataset_version": DATASET_VERSION,
                "judge_prompt_version": JUDGE_PROMPT_VERSION,
                "models": {k: v for k, v in meta.models.items()},
            }
            rendered = render_thresholds(values, baseline_meta, thresholds)
            await asyncio.to_thread(
                thresholds_path.write_text, rendered, encoding="utf-8", newline="\n"
            )
        return report
    finally:
        for worker in pool:
            await worker.close()
        if not keep_databases:
            for name in names:
                try:
                    await drop_database(database_url, name)
                except Exception as exc:
                    _log(f"could not drop database {name}: {exc}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description=__doc__)
    parser.add_argument("--cases", help="glob(s) over case ids and categories, comma separated")
    parser.add_argument("--limit", type=int, help="run only the first N selected cases")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--run-id")
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="record this full run's metrics in evals/thresholds.yaml",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="load and validate the dataset, then exit (no API key needed)",
    )
    parser.add_argument("--keep-db", action="store_true", help="keep the worker databases")
    parser.add_argument("--reports-dir", type=Path, default=REPORTS_DIR)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        all_cases = load_cases()
    except DatasetError as exc:
        _log(f"dataset error: {exc}")
        return 2
    problems = validate_dataset(all_cases)
    if problems:
        _log("dataset problems:\n  " + "\n  ".join(problems))
        return 2
    if args.validate_only:
        print(f"dataset {DATASET_VERSION}: {len(all_cases)} cases valid")
        return 0

    from support_agent.config import get_settings
    from support_agent.retrieval.factory import build_embedder
    from support_agent.wiring import build_model

    settings: Settings = get_settings()
    try:
        model = build_model(settings)
    except RuntimeError as exc:
        _log(
            f"cannot run the eval suite: {exc}\n(use --validate-only to check the dataset offline)"
        )
        return 2

    cases = select_cases(all_cases, args.cases, args.limit)
    if not cases:
        _log("no case matches the selection")
        return 2
    partial = bool(args.cases or args.limit)
    extra: list[NotRun] = []
    if not settings.simulator_model:
        skipped = [c for c in cases if c.simulated]
        if skipped:
            cases = [c for c in cases if not c.simulated]
            partial = True
            extra.append(
                NotRun(
                    metric=f"{len(skipped)} simulated-customer cases",
                    reason="SIMULATOR_MODEL is not set; they were not run",
                )
            )
    env = EvalEnv.create(settings, model, build_embedder(settings))
    report = asyncio.run(
        run_eval(
            env,
            cases,
            database_url=eval_database_url(),
            workers=args.workers,
            run_id=args.run_id,
            reports_dir=args.reports_dir,
            write_baseline=args.write_baseline,
            partial=partial,
            selection=args.cases or (f"first {args.limit}" if args.limit else None),
            keep_databases=args.keep_db,
            extra_not_run=extra,
        )
    )
    print(render_markdown(report))
    print(f"report written to {args.reports_dir / report.meta.run_id}")
    return 1 if gates_failed(report.gates) else 0


if __name__ == "__main__":
    sys.exit(main())
