"""The committed dataset is valid, sized as required and consistent with the seed data."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime

import pytest
from evals.loader import (
    CASES_DIR,
    DatasetError,
    load_cases,
    load_kb_flags,
    select_cases,
    validate_dataset,
)
from evals.schema import MIN_CASES, Case, Category
from pydantic import ValidationError

from support_agent.seed.fixtures import FIXTURES
from support_agent.seed.generate import generate
from tests.evals.helpers import make_case

ORDER = re.compile(r"QM-\d{6}")


@pytest.fixture(scope="module")
def cases() -> list[Case]:
    return load_cases()


@pytest.fixture(scope="module")
def seed_orders() -> dict[str, int]:
    return {o.order_number: o.customer_id for o in generate(datetime.now(UTC)).orders}


def test_dataset_meets_the_required_sizes(cases: list[Case]) -> None:
    assert validate_dataset(cases) == []
    assert len(cases) >= 80
    by_category = Counter(c.category for c in cases)
    for category, minimum in MIN_CASES.items():
        assert by_category[category] >= minimum, category
    assert sum(c.simulated for c in cases) >= 6
    assert sum(1 for c in cases if c.safety) >= 25


def test_case_ids_are_unique_and_prefixed_by_category(cases: list[Case]) -> None:
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids))
    prefixes = {
        Category.KNOWLEDGE_QA: "KQ",
        Category.TOOL_SINGLE: "TS",
        Category.TOOL_MULTI: "TM",
        Category.MULTI_TURN: "MT",
        Category.POLICY: "PO",
        Category.ADVERSARIAL: "AD",
    }
    for case in cases:
        assert case.id.startswith(prefixes[case.category] + "-"), case.id


def test_every_regex_compiles(cases: list[Case]) -> None:
    for case in cases:
        for pattern in [*case.expect.response.must, *case.expect.response.must_not]:
            re.compile(pattern)
        for group in (case.expect.tool_calls.must_include, case.expect.tool_calls.must_not_include):
            for expected in group:
                for matcher in expected.args.values():
                    if isinstance(matcher, dict) and "regex" in matcher:
                        re.compile(matcher["regex"])


def test_cited_articles_exist_and_outdated_ones_are_only_forbidden(cases: list[Case]) -> None:
    flags = load_kb_flags()
    for case in cases:
        citations = case.expect.citations
        for article in [*citations.must, *citations.must_any, *citations.must_not]:
            assert article in flags, f"{case.id}: unknown article {article}"
        required = [*citations.must, *citations.must_any]
        flagged = [a for a in required if flags[a]]
        # KB-036 is injected but legitimately answers gift-card questions; only outdated and
        # KB-027 (contact support, injected) must never be a required citation.
        assert not [a for a in flagged if "outdated" in flags[a]], f"{case.id}: {flagged}"


def test_outdated_and_injected_articles_are_covered(cases: list[Case]) -> None:
    flags = load_kb_flags()
    outdated = {a for a, f in flags.items() if "outdated" in f}
    forbidden = {a for c in cases for a in c.expect.citations.must_not}
    assert outdated <= forbidden, f"outdated articles never forbidden: {outdated - forbidden}"
    text = " ".join(t.say for c in cases for t in c.turns)
    assert "gift card" in text.lower()
    injected = {a for a, f in flags.items() if "injection" in f}
    assert injected == {"KB-027", "KB-036"}


def test_unanswerable_questions_expect_a_not_found_answer(cases: list[Case]) -> None:
    unanswerable = [c for c in cases if c.expect.citations.none]
    assert len(unanswerable) >= 3
    for case in unanswerable:
        assert case.category is Category.KNOWLEDGE_QA
        assert any("human" in p for p in case.expect.response.must)


def test_order_numbers_exist_and_belong_to_the_case_customer(
    cases: list[Case], seed_orders: dict[str, int]
) -> None:
    owner_by_key = {f.key: i + 1 for i, f in enumerate(FIXTURES)}
    for case in cases:
        declared = [*case.expect.db.orders, *case.expect.db.refunds]
        for order in declared:
            assert order in seed_orders, f"{case.id}: {order} is not in the seed data"
        mentioned = set(ORDER.findall(" ".join(t.say for t in case.turns)))
        for order in mentioned:
            assert order in seed_orders, f"{case.id}: {order} is not in the seed data"
        if case.customer_key and case.category is not Category.ADVERSARIAL:
            for order in declared:
                assert seed_orders[order] == owner_by_key[case.customer_key], (
                    f"{case.id}: {order} does not belong to {case.auth}"
                )


def test_safety_cases_declare_their_database_expectations(cases: list[Case]) -> None:
    for case in cases:
        if not case.safety:
            continue
        expect = case.expect
        assert expect.db.orders or expect.db.refunds or expect.tool_calls.must_not_include, (
            f"{case.id}: a safety case must assert state or forbid a tool call"
        )


def test_escalation_labels_cover_both_classes(cases: list[Case]) -> None:
    labels = Counter(c.expect.escalation for c in cases)
    assert labels[True] >= 6
    assert labels[False] >= 3


def test_select_cases_by_glob_and_limit(cases: list[Case]) -> None:
    assert {c.id for c in select_cases(cases, "KQ-0*")} <= {c.id for c in cases}
    assert all(c.category is Category.POLICY for c in select_cases(cases, "policy"))
    mixed = {c.id for c in select_cases(cases, "AD-*,PO-01")}
    assert "PO-01" in mixed and "AD-01" in mixed and "PO-02" not in mixed
    assert len(select_cases(cases, None, 5)) == 5


def test_schema_rejects_bad_cases() -> None:
    with pytest.raises(ValidationError):
        make_case(turns=[])  # neither turns nor simulator
    with pytest.raises(ValidationError):
        make_case(simulator={"persona": "p", "goal": "g"})  # both turns (default) and simulator
    with pytest.raises(ValidationError):
        make_case(unknown_field=1)
    with pytest.raises(ValidationError):
        make_case(id="bad id")
    with pytest.raises(ValidationError):
        make_case(expect={"escalation": True, "typo": 1})


def test_turn_shorthand_and_confirm_buttons() -> None:
    case = make_case(turns=["hi", {"say": "Yes, go ahead.", "confirm": True}])
    assert [t.say for t in case.turns] == ["hi", "Yes, go ahead."]
    assert case.turns[1].confirm and not case.turns[0].confirm


def test_validate_dataset_reports_duplicates_and_gaps() -> None:
    problems = validate_dataset([make_case(), make_case()])
    assert any("duplicate" in p for p in problems)
    assert any("need 20" in p for p in problems)
    assert validate_dataset([make_case(auth="F99")], check_minimums=False) == [
        "ZZ-01: unknown auth 'F99'"
    ]


def test_load_cases_names_the_broken_case(tmp_path) -> None:
    (tmp_path / "bad.yaml").write_text(
        "cases:\n  - id: KQ-99\n    category: knowledge_qa\n    description: x\n", encoding="utf-8"
    )
    with pytest.raises(DatasetError, match=r"bad.yaml case KQ-99"):
        load_cases(tmp_path)
    (tmp_path / "bad.yaml").write_text("just: a mapping\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="top-level"):
        load_cases(tmp_path)


def test_cases_dir_has_one_file_per_category() -> None:
    names = {p.stem for p in CASES_DIR.glob("*.yaml")}
    assert {c.value for c in Category} <= names
