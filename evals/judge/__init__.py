"""LLM judge for groundedness and citation correctness, with a hand-labeled spot-check set."""

from evals.judge.judge import (
    JUDGE_PROMPT_VERSION,
    Judge,
    JudgeInput,
    judge_inputs_for,
)
from evals.judge.spotcheck import SpotCheckReport, load_handlabeled, run_spotcheck

__all__ = [
    "JUDGE_PROMPT_VERSION",
    "Judge",
    "JudgeInput",
    "SpotCheckReport",
    "judge_inputs_for",
    "load_handlabeled",
    "run_spotcheck",
]
