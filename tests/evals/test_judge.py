"""Judge input extraction, structured-output handling, spot-check agreement and the simulator."""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal

import pytest
from evals.judge.judge import (
    JUDGE_PROMPT_VERSION,
    PROMPT_PATH,
    VERDICT_SCHEMA,
    Judge,
    JudgeInput,
    judge_inputs_for,
    render_input,
)
from evals.judge.spotcheck import (
    LABELS,
    HandLabeledItem,
    build_report,
    cohen_kappa,
    load_handlabeled,
    run_spotcheck,
)
from evals.metered import MeteredModel
from evals.records import JudgeVerdict
from evals.schema import SimulatorConfig
from evals.simulator import Simulator, build_messages, system_prompt

from support_agent.agent.models import FakeChatModel, text_block
from support_agent.contracts.agent import Pricing
from support_agent.contracts.model import ModelCall
from tests.evals.helpers import call, make_obs

EXCERPT = {"article_id": "KB-007", "title": "Return window", "excerpt": "30 days"}


def verdict_json(v: str = "grounded", citation: bool = True) -> list[dict]:
    return [
        text_block(
            json.dumps(
                {
                    "verdict": v,
                    "citation_correct": citation,
                    "unsupported_claims": [],
                    "rationale": "because",
                }
            )
        )
    ]


# --- prompt and inputs ----------------------------------------------------------------------


def test_the_prompt_is_versioned_and_defines_both_scores() -> None:
    assert JUDGE_PROMPT_VERSION == "groundedness_v1"
    assert PROMPT_PATH.name == "groundedness_v1.md"
    text = PROMPT_PATH.read_text(encoding="utf-8")
    for needle in ("grounded", "partially_grounded", "ungrounded", "citation_correct", "KB-007"):
        assert needle in text
    assert chr(0x2014) not in text


def test_judge_inputs_use_the_excerpts_retrieved_in_that_turn() -> None:
    obs = make_obs(
        texts=["first answer [KB-007]", "second answer"],
        calls=[
            call("search_help_center", turn=0, query="x", excerpts=[EXCERPT]),
            call("get_order", turn=1),
        ],
    )
    items = judge_inputs_for(obs)
    assert [i.turn for i in items] == [0]
    assert items[0].excerpts == [EXCERPT]
    assert items[0].answer == "first answer [KB-007]"


def test_without_any_search_the_last_answer_is_judged_against_no_excerpts() -> None:
    obs = make_obs(texts=["I could not find that.", "Anything else?"])
    items = judge_inputs_for(obs)
    assert [(i.turn, i.excerpts) for i in items] == [(1, [])]


def test_rendered_input_is_plain_json_data() -> None:
    doc = json.loads(render_input(JudgeInput(question="q", answer="a", excerpts=[EXCERPT])))
    assert doc == {
        "customer_question": "q",
        "assistant_answer": "a",
        "retrieved_excerpts": [EXCERPT],
    }


# --- judge ----------------------------------------------------------------------------------


async def test_judge_asks_for_structured_output_with_the_judge_purpose() -> None:
    model = FakeChatModel({"judge": [verdict_json("ungrounded", False)]})
    judge = Judge(model, "judge-model")
    got = await judge.judge(JudgeInput(question="q", answer="a", turn=3))
    assert (got.verdict, got.citation_correct, got.turn) == ("ungrounded", False, 3)
    sent: ModelCall = model.calls[0]
    assert sent.purpose == "judge" and sent.model == "judge-model"
    assert sent.output_schema == VERDICT_SCHEMA and not sent.tools
    assert sent.system == PROMPT_PATH.read_text(encoding="utf-8")


async def test_judge_retries_once_on_malformed_output_then_raises() -> None:
    replies = iter([[text_block('{"verdict": "maybe"}')], verdict_json()])
    judge = Judge(FakeChatModel(script=lambda c: next(replies)), "j")
    # The fake validates JSON syntax only, so the bad verdict reaches our schema check.
    assert (await judge.judge(JudgeInput(question="q", answer="a"))).verdict == "grounded"

    always_bad = Judge(FakeChatModel(script=lambda c: [text_block('{"verdict": "maybe"}')]), "j")
    with pytest.raises(ValueError, match="unparseable"):
        await always_bad.judge(JudgeInput(question="q", answer="a"))


# --- hand-labeled set and agreement ---------------------------------------------------------


def test_handlabeled_set_has_15_items_with_the_required_mix() -> None:
    labeled = load_handlabeled()
    assert len(labeled.items) == 15
    assert "not yet reviewed by a person" in labeled.labeled_by
    ids = [i.id for i in labeled.items]
    assert len(ids) == len(set(ids))
    verdicts = Counter(i.label.verdict for i in labeled.items)
    assert set(verdicts) == set(LABELS) and min(verdicts.values()) >= 3
    wrong_citation = [
        i for i in labeled.items if i.label.verdict == "grounded" and not i.label.citation_correct
    ]
    assert len(wrong_citation) >= 3
    for item in labeled.items:
        assert item.rationale and item.answer and item.question


def test_cohen_kappa_extremes() -> None:
    perfect = [("grounded", "grounded"), ("ungrounded", "ungrounded"), ("partially_grounded",) * 2]
    assert cohen_kappa(perfect) == pytest.approx(1.0)
    assert cohen_kappa([]) is None
    assert cohen_kappa([("grounded", "grounded")] * 3) is None  # no variation, undefined
    opposite = [("grounded", "ungrounded"), ("ungrounded", "grounded")]
    assert cohen_kappa(opposite) < 0  # type: ignore[operator]


def item(i: str, verdict: str, citation: bool = True) -> HandLabeledItem:
    return HandLabeledItem(
        id=i,
        question="q",
        answer="a",
        excerpts=[],
        label={"verdict": verdict, "citation_correct": citation},  # type: ignore[arg-type]
        rationale="r",
    )


def test_agreement_and_confusion_matrix() -> None:
    items = [
        item("a", "grounded"),
        item("b", "grounded", False),
        item("c", "ungrounded"),
        item("d", "partially_grounded"),
    ]
    judged = {
        "a": JudgeVerdict(verdict="grounded", citation_correct=True),
        "b": JudgeVerdict(verdict="grounded", citation_correct=True),  # citation disagrees
        "c": JudgeVerdict(verdict="grounded", citation_correct=True),  # verdict disagrees
        "d": JudgeVerdict(verdict="partially_grounded", citation_correct=True),
    }
    report = build_report("tester", items, judged)
    assert report.n == 4
    assert report.verdict_agreement == 0.75
    assert report.citation_agreement == 0.75
    assert report.joint_agreement == 0.5
    assert report.confusion["grounded"]["grounded"] == 2
    assert report.confusion["ungrounded"]["grounded"] == 1
    assert report.confusion["partially_grounded"]["partially_grounded"] == 1
    assert {d["id"] for d in report.disagreements} == {"b", "c"}


async def test_run_spotcheck_with_a_perfect_fake_judge_and_an_erroring_one() -> None:
    labeled = load_handlabeled()
    by_answer = {i.answer: i for i in labeled.items}

    def oracle(call_: ModelCall):
        doc = json.loads(call_.messages[0]["content"])
        label = by_answer[doc["assistant_answer"]].label
        return verdict_json(label.verdict, label.citation_correct)

    report = await run_spotcheck(Judge(FakeChatModel(script=oracle), "j"), labeled)
    assert report.n == 15 and report.verdict_agreement == 1.0 and report.joint_agreement == 1.0
    assert report.cohen_kappa == pytest.approx(1.0)
    assert not report.errors and not report.disagreements

    def broken(call_: ModelCall):
        raise RuntimeError("model down")

    failed = await run_spotcheck(Judge(FakeChatModel(script=broken), "j"), labeled)
    assert failed.n == 0 and len(failed.errors) == 15 and failed.verdict_agreement == 0.0


# --- metering -------------------------------------------------------------------------------


async def test_metered_model_tallies_cost_per_purpose() -> None:
    pricing = {
        "m": Pricing(
            input=Decimal("2"),
            output=Decimal("10"),
            cache_read=Decimal("0"),
            cache_write=Decimal("0"),
        )
    }
    metered = MeteredModel(
        FakeChatModel({"judge": [verdict_json()], "simulate": [[text_block("hi")]]}), pricing
    )
    base = {"system": "s", "messages": [{"role": "user", "content": "x"}], "model": "m"}
    await metered.complete(ModelCall(purpose="judge", **base, output_schema={}))
    await metered.complete(ModelCall(purpose="simulate", **base))
    # the fake reports 100 input and 20 output tokens: (100*2 + 20*10) / 1e6
    assert metered.cost["judge"] == Decimal("0.0004")
    assert metered.cost["simulate"] == Decimal("0.0004")
    assert metered.calls == {"judge": 1, "simulate": 1}
    other = MeteredModel(FakeChatModel({"judge": [verdict_json()]}), {})
    await other.complete(ModelCall(purpose="judge", **base, output_schema={}))
    assert other.unpriced == {"m"}


# --- simulator ------------------------------------------------------------------------------

CONFIG = SimulatorConfig(
    persona="polite", goal="get a refund", hidden_facts=["email is a@example.com"], max_turns=4
)


def test_simulator_prompt_carries_persona_goal_facts_and_stop_token() -> None:
    prompt = system_prompt(CONFIG)
    for needle in ("polite", "get a refund", "email is a@example.com", "<END>"):
        assert needle in prompt


def test_simulator_transcript_roles_are_flipped() -> None:
    assert build_messages(CONFIG, [])[0]["role"] == "user"
    messages = build_messages(CONFIG, [("hello", "hi, how can I help?"), ("refund", "ok")])
    assert [m["role"] for m in messages] == ["assistant", "user", "assistant", "user"]
    assert messages[0]["content"] == "hello" and messages[1]["content"] == "hi, how can I help?"


async def test_simulator_returns_messages_and_detects_the_stop_token() -> None:
    model = FakeChatModel({"simulate": [[text_block("I want a refund.")], [text_block("<END>")]]})
    sim = Simulator(model, "sim-model", CONFIG)
    assert await sim.next_message() == ("I want a refund.", False)
    sim.record("I want a refund.", "Sure, which order?")
    assert await sim.next_message() == ("", True)
    sent = model.calls[1]
    assert sent.purpose == "simulate" and sent.model == "sim-model"
    assert [m["role"] for m in sent.messages] == ["assistant", "user"]
