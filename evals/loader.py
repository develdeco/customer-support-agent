"""Load and validate the versioned case files."""

from __future__ import annotations

import fnmatch
from collections import Counter
from pathlib import Path

import yaml

from evals.schema import MIN_CASES, Case, Category
from support_agent.config import REPO_ROOT

DATASET_VERSION = "v1"
EVALS_DIR = REPO_ROOT / "evals"
DATASET_DIR = EVALS_DIR / "datasets" / DATASET_VERSION
CASES_DIR = DATASET_DIR / "cases"
KB_LABELS = DATASET_DIR / "kb_labels.yaml"
RETRIEVAL_QUERIES = DATASET_DIR / "retrieval_queries.yaml"
FIXTURE_KEYS = tuple(f"F{i:02d}" for i in range(1, 17))


class DatasetError(ValueError):
    """The dataset is malformed. The message names the file and the case."""


def load_cases(cases_dir: Path = CASES_DIR) -> list[Case]:
    cases: list[Case] = []
    for path in sorted(cases_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        items = raw.get("cases") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise DatasetError(f"{path.name}: expected a top-level 'cases' list")
        for index, item in enumerate(items):
            try:
                cases.append(Case.model_validate(item))
            except ValueError as exc:
                label = item.get("id", f"#{index}") if isinstance(item, dict) else f"#{index}"
                raise DatasetError(f"{path.name} case {label}: {exc}") from exc
    return cases


def validate_dataset(cases: list[Case], *, check_minimums: bool = True) -> list[str]:
    """Cross-case checks. Returns a list of problems (empty when the dataset is sound)."""
    problems: list[str] = []
    counts = Counter(c.id for c in cases)
    problems += [f"duplicate case id {i}" for i, n in counts.items() if n > 1]
    for case in cases:
        if case.auth != "guest" and case.auth not in FIXTURE_KEYS:
            problems.append(f"{case.id}: unknown auth {case.auth!r}")
        if case.simulated and case.category is not Category.MULTI_TURN:
            problems.append(f"{case.id}: simulated cases belong to multi_turn")
    if check_minimums:
        by_category = Counter(c.category for c in cases)
        for category, minimum in MIN_CASES.items():
            if by_category[category] < minimum:
                problems.append(f"{category.value}: {by_category[category]} cases, need {minimum}")
        simulated = sum(c.simulated for c in cases)
        if simulated < 6:
            problems.append(f"only {simulated} simulated-customer cases, need 6")
        if len(cases) < 80:
            problems.append(f"only {len(cases)} cases in total, need 80")
    return problems


def select_cases(
    cases: list[Case], pattern: str | None = None, limit: int | None = None
) -> list[Case]:
    """`pattern` is a glob (comma separated list) matched against case ids and categories."""
    if pattern:
        patterns = [p.strip() for p in pattern.split(",") if p.strip()]
        cases = [
            c
            for c in cases
            if any(
                fnmatch.fnmatchcase(c.id, p) or fnmatch.fnmatchcase(c.category.value, p)
                for p in patterns
            )
        ]
    return cases[:limit] if limit else cases


def load_kb_flags(path: Path = KB_LABELS) -> dict[str, list[str]]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {a["id"]: list(a.get("flags") or []) for a in raw["articles"]}
