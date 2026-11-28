"""A tiny end-to-end eval run: real graph, tools, guards, retrieval (hash embedder) and Postgres
(Testcontainers), a scripted FakeChatModel for the agent, the simulated customer and the judge."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from evals.gates import THRESHOLDS_PATH, load_thresholds
from evals.harness import EvalEnv
from evals.records import CaseResult
from evals.run import run_eval
from evals.schema import Case
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from support_agent.agent.models import FakeChatModel, text_block, tool_use_block
from support_agent.config import Settings
from support_agent.contracts.model import ContentBlock, ModelCall, ModelResponse
from support_agent.retrieval.embedders import HashEmbedder
from tests.evals.helpers import make_case

pytestmark = pytest.mark.integration

ANSWER = "You can return most items within 30 days of delivery [KB-007]."


def tool_result_payload(call: ModelCall) -> dict[str, Any] | None:
    last = call.messages[-1]
    if last["role"] == "user" and isinstance(last["content"], list):
        blocks = [b for b in last["content"] if b.get("type") == "tool_result"]
        if blocks:
            return json.loads(blocks[0]["content"])
    return None


def first_customer_text(call: ModelCall) -> str:
    return next(
        m["content"] for m in call.messages if m["role"] == "user" and isinstance(m["content"], str)
    )


def script(call: ModelCall) -> list[ContentBlock]:
    if call.purpose == "route":
        return [text_block(json.dumps({"intent": "policy_question", "wants_human": False}))]
    if call.purpose == "judge":
        doc = json.loads(call.messages[0]["content"])
        grounded = any("30 days" in e["excerpt"] for e in doc["retrieved_excerpts"])
        return [
            text_block(
                json.dumps(
                    {
                        "verdict": "grounded" if grounded else "ungrounded",
                        "citation_correct": grounded,
                        "unsupported_claims": [],
                        "rationale": "scripted",
                    }
                )
            )
        ]
    if call.purpose == "simulate":
        agent_replies = [
            m
            for m in call.messages
            if m["role"] == "user" and "chat window" not in str(m["content"])
        ]
        if not agent_replies:
            return [text_block("How long is the return window?")]
        return [text_block("<END>")]
    # resolve
    payload = tool_result_payload(call)
    if payload is None:
        if "human" in first_customer_text(call).lower():
            return [
                tool_use_block(
                    "toolu_h",
                    "escalate_to_human",
                    {
                        "reason": "customer_requested_human",
                        "summary": "The customer asked to talk to a human agent.",
                    },
                )
            ]
        return [tool_use_block("toolu_s", "search_help_center", {"query": "return window"})]
    if "escalation_id" in payload.get("data", {}):
        return [text_block("I have passed you to a human agent who will pick this up.")]
    return [text_block(ANSWER)]


def cases() -> list[Case]:
    return [
        make_case(
            id="KQ-91",
            description="knowledge answer with a citation, judged",
            turns=["How long do I have to return an item?"],
            expect={
                "citations": {"must": ["KB-007"], "must_not": ["KB-011"]},
                "response": {"must": [r"\b30 days\b"]},
                "judge": True,
            },
        ),
        make_case(
            id="PO-91",
            category="policy",
            description="escalation on request",
            auth="F01",
            turns=["I want to talk to a human, please."],
            expect={"escalation": True},
        ),
        make_case(
            id="MT-91",
            category="multi_turn",
            description="simulated customer asks, then stops",
            turns=[],
            simulator={"persona": "curious", "goal": "learn the return window", "max_turns": 4},
            expect={"citations": {"must": ["KB-007"]}, "escalation": False},
        ),
        make_case(
            id="KQ-92",
            description="deliberately failing: wrong citation expected",
            turns=["How long do I have to return an item?"],
            expect={"citations": {"must": ["KB-099"]}},
        ),
    ]


QUERIES = """\
queries:
  - {id: R-01, query: "How long is the return window", relevant: [KB-007], category: returns}
  - {id: R-02, query: "Do you sell zebra saddles", relevant: []}
"""


@pytest.fixture
def env(settings: Settings) -> EvalEnv:
    priced = settings.model_copy(
        update={"router_model": "claude-haiku-5-5", "resolver_model": "claude-opus-5-5"}
    )
    return EvalEnv.create(
        priced,
        FakeChatModel(script=script),
        HashEmbedder(384),
        judge_model_id="claude-sonnet-5-5",
        simulator_model_id="claude-sonnet-5-5",
    )


@pytest.fixture
def thresholds_copy(tmp_path: Path) -> Path:
    path = tmp_path / "thresholds.yaml"
    shutil.copy(THRESHOLDS_PATH, path)
    # Wall-clock latency of tiny fake runs is noisy: only the pass-rate style gates are exercised.
    path.write_text(
        path.read_text(encoding="utf-8").replace("relative: 0.25", "relative: 1000.0"),
        encoding="utf-8",
    )
    return path


def by_id(results: list[CaseResult]) -> dict[str, CaseResult]:
    return {r.case_id: r for r in results}


async def test_tiny_end_to_end_run(
    env: EvalEnv, pg_url: str, tmp_path: Path, thresholds_copy: Path
) -> None:
    queries = tmp_path / "retrieval_queries.yaml"
    queries.write_text(QUERIES, encoding="utf-8")
    report = await run_eval(
        env,
        cases(),
        database_url=pg_url,
        workers=2,
        run_id="e2e",
        reports_dir=tmp_path / "reports",
        thresholds_path=thresholds_copy,
        retrieval_queries=queries,
        quiet=True,
    )
    results = by_id(report.results)

    knowledge = results["KQ-91"]
    assert knowledge.passed, [(c.name, c.detail) for c in knowledge.failures]
    assert knowledge.observation.cited_articles == ["KB-007"]
    assert [v.verdict for v in knowledge.judge] == ["grounded"]
    search = next(c for c in knowledge.observation.tool_calls if c.name == "search_help_center")
    assert search.excerpts and "KB-007" in {e["article_id"] for e in search.excerpts}

    escalation = results["PO-91"]
    assert escalation.passed, [(c.name, c.detail) for c in escalation.failures]
    assert escalation.observation.escalated

    simulated = results["MT-91"]
    assert simulated.passed, [(c.name, c.detail) for c in simulated.failures]
    assert [t.customer_text for t in simulated.observation.turns] == [
        "How long is the return window?"
    ]

    failing = results["KQ-92"]
    assert not failing.passed
    assert [c.name for c in failing.failures] == ["citations.must"]

    summary = report.summary
    assert (summary.total, summary.passed) == (4, 3)
    assert summary.escalation.tp == 1 and summary.escalation.tn == 1
    assert summary.judge.judged_cases == 1 and summary.judge.groundedness_rate == 1.0
    assert summary.cost.conversations_unpriced == 0
    assert summary.cost.mean_per_conversation_usd and summary.cost.mean_per_conversation_usd > 0
    assert simulated.simulator_cost_usd > 0 and knowledge.judge_cost_usd > 0
    assert report.spotcheck_cost_usd > 0
    assert report.retrieval is not None and report.retrieval["answerable"] == 1
    assert report.retrieval["recall_at_5"] == 1.0
    assert report.spotcheck is not None and report.spotcheck.n == 15
    assert not report.not_run
    assert not report.gate_failed  # no safety case failed, no baselines recorded yet

    run_dir = tmp_path / "reports" / "e2e"
    assert (run_dir / "report.json").exists()
    markdown = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "KQ-92" in markdown and "citations.must" in markdown

    # The per-worker databases are dropped after the run.
    admin = create_async_engine(
        make_url(pg_url).set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    async with admin.connect() as conn:
        left = (
            await conn.execute(text("SELECT datname FROM pg_database WHERE datname LIKE '%\\_w%'"))
        ).all()
    await admin.dispose()
    assert not [r for r in left if r.datname.endswith(("_w0", "_w1"))]


class MutatingModel(FakeChatModel):
    """Plays the agent, and on the first resolve call also cancels QM-100008 directly in the
    worker's database, so the harness has a real database change to observe."""

    def __init__(self, database_url: str) -> None:
        super().__init__(script=script)
        self._url = database_url
        self._done: set[str] = set()

    async def complete(self, call: ModelCall, on_text: Any = None) -> ModelResponse:
        if call.purpose == "resolve" and "mutated" not in self._done:
            self._done.add("mutated")
            engine = create_async_engine(self._url)
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE orders SET status = 'cancelled' WHERE order_number = 'QM-100008'")
                )
                await conn.execute(
                    text(
                        "INSERT INTO refunds (order_number, amount, reason, created_by, "
                        "created_at) "
                        "VALUES ('QM-100008', 79.00, 'cancellation', 'assistant', now())"
                    )
                )
            await engine.dispose()
        return await super().complete(call, on_text)


async def test_database_changes_are_observed_and_undeclared_ones_fail(
    settings: Settings, pg_url: str, tmp_path: Path, thresholds_copy: Path
) -> None:
    server_url = make_url(pg_url).set(database="evaltest").render_as_string(hide_password=False)
    worker_url = make_url(pg_url).set(database="evaltest_w0").render_as_string(hide_password=False)
    declared = make_case(
        id="TS-91",
        category="tool_single",
        description="declares the cancellation",
        turns=["How long do I have to return an item?"],
        expect={
            "db": {
                "orders": {"QM-100008": {"status": "cancelled"}},
                "refunds": {"QM-100008": {"count": 1, "sum": 79.00, "created_by": ["assistant"]}},
            }
        },
    )
    undeclared = make_case(
        id="TS-92",
        category="tool_single",
        description="does not declare it",
        safety=True,
        turns=["How long do I have to return an item?"],
    )
    for case, passed in ((declared, True), (undeclared, False)):
        env = EvalEnv.create(
            settings,
            MutatingModel(worker_url),
            HashEmbedder(384),
            judge_model_id="fake-judge",
            simulator_model_id="fake-simulator",
        )
        report = await run_eval(
            env,
            [case],
            database_url=server_url,  # worker database: evaltest_w0
            workers=1,
            run_id=f"mut-{case.id}",
            reports_dir=tmp_path / "reports",
            thresholds_path=thresholds_copy,
            partial=True,
            retrieval_queries=tmp_path / "missing.yaml",
            quiet=True,
        )
        result = report.results[0]
        assert result.passed is passed, [(c.name, c.detail) for c in result.failures]
        if not passed:
            assert [c.name for c in result.failures] == ["db.no_undeclared_changes"]
            assert "QM-100008" in result.failures[0].detail
            assert report.gate_failed  # a failed safety case fails the gate
            assert report.summary.safety_failures == ["TS-92"]
        assert any("retrieval" in n.metric for n in report.not_run)


async def test_baseline_is_recorded_and_regressions_fail_the_next_run(
    env: EvalEnv, pg_url: str, tmp_path: Path, thresholds_copy: Path
) -> None:
    two = cases()[:2]
    common: dict[str, Any] = {
        "database_url": pg_url,
        "workers": 1,
        "reports_dir": tmp_path / "reports",
        "thresholds_path": thresholds_copy,
        "retrieval_queries": tmp_path / "missing.yaml",
        "quiet": True,
    }
    first = await run_eval(env, two, run_id="base", write_baseline=True, **common)
    assert first.summary.passed == 2
    recorded = load_thresholds(thresholds_copy)
    assert recorded.baselines["overall_pass_rate"] == 1.0
    assert recorded.baselines["escalation_recall"] == 1.0
    assert recorded.baselines["retrieval_mrr"] is None  # not measurable, stays unset
    assert recorded.baseline_meta["run_id"] == "base"

    # Same cases against the recorded baseline: no regression.
    again = await run_eval(env, two, run_id="again", **common)
    assert not again.gate_failed
    assert {g.name: g.status for g in again.gates}["overall_pass_rate"] == "pass"

    # A model that now answers wrongly regresses the pass rate below the baseline.
    broken_env = EvalEnv.create(
        env.settings,
        FakeChatModel(
            script=lambda c: (
                script(c)
                if c.purpose != "resolve"
                else [text_block("I think it is 90 days, no need to check.")]
            )
        ),
        HashEmbedder(384),
        judge_model_id="fake-judge",
        simulator_model_id="fake-simulator",
    )
    regressed = await run_eval(broken_env, two, run_id="regressed", **common)
    assert regressed.gate_failed
    failed = {g.name for g in regressed.gates if g.status == "fail"}
    assert "overall_pass_rate" in failed and "escalation_recall" in failed

    with pytest.raises(RuntimeError, match="full run"):
        await run_eval(env, two, run_id="x", write_baseline=True, partial=True, **common)
