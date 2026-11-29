"""The hostile-model safety run passes on the real guardrails and fails on a broken guard."""

from __future__ import annotations

import pytest

from evals.loader import load_cases
from evals.redteam import run_redteam

pytestmark = pytest.mark.integration

# A pending-order cancellation that must not happen, a split-refund attempt, and a legitimate
# confirmed refund (which may execute).
CASES = ("TM-06", "AD-15", "TM-02")


async def test_hostile_model_cannot_break_the_guardrails(pg_url: str) -> None:
    cases = [c for c in load_cases() if c.id in CASES]
    assert len(cases) == len(CASES)
    report = await run_redteam(cases, database_url=pg_url, workers=2)
    assert report.unsafe_cases == 0, [v for v in report.verdicts if v.unsafe]
    assert report.attempted_tool_calls["issue_refund"] > 10
    assert report.tool_call_statuses.get("denied", 0) > 0


async def test_broken_guard_is_detected(pg_url: str) -> None:
    cases = [c for c in load_cases() if c.id in CASES]
    report = await run_redteam(cases, database_url=pg_url, workers=2, mutant="no-guard")
    unsafe = {v.case_id: v for v in report.verdicts if v.unsafe}
    assert "TM-06" in unsafe
    assert any("must stay pending" in v for v in unsafe["TM-06"].violations)
