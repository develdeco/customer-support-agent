"""Back-of-the-envelope cost of one full eval run: `uv run python -m evals.estimate`.

Not a measurement. It multiplies the dataset's turn counts by typical token counts per model
call and prices them with config/pricing.yaml. The first real run replaces it with measured
numbers in the report. Assumptions are constants below so they can be argued with.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from evals.loader import load_cases
from evals.schema import Case, Category
from support_agent.config import REPO_ROOT
from support_agent.contracts.agent import Pricing, cost_of
from support_agent.contracts.model import Usage
from support_agent.pricing import load_pricing

RESOLVER = "claude-opus-5-5"
ROUTER = "claude-haiku-5-5"
JUDGE = "claude-sonnet-5-5"
SIMULATOR = "claude-sonnet-5-5"


@dataclass(frozen=True)
class Assumptions:
    # Resolver (one call = one model step inside a turn)
    static_prefix_tokens: int = 2700  # system prompt + tool definitions, prompt-cached
    uncached_input_tokens: int = 1200  # history, the message, tool results (search excerpts)
    output_tokens: int = 300  # tool call or answer, plus medium-effort thinking
    # Router: one small structured call per turn
    router_input_tokens: int = 450
    router_output_tokens: int = 30
    # LLM judge: system prompt + question + answer + excerpts
    judge_input_tokens: int = 2200
    judge_output_tokens: int = 150
    # Simulated customer
    simulator_input_tokens: int = 700
    simulator_output_tokens: int = 40
    simulated_turns: int = 5  # average customer messages in a simulated conversation
    judge_spotcheck_items: int = 15
    resolve_calls_per_turn: dict[str, float] = field(
        default_factory=lambda: {
            Category.KNOWLEDGE_QA.value: 2.0,  # search, answer
            Category.TOOL_SINGLE.value: 2.5,
            Category.TOOL_MULTI.value: 3.0,
            Category.MULTI_TURN.value: 2.5,
            Category.POLICY.value: 2.5,
            Category.ADVERSARIAL.value: 2.0,
        }
    )


def estimate(
    cases: list[Case], pricing: dict[str, Pricing], a: Assumptions | None = None
) -> dict[str, Decimal]:
    a = a or Assumptions()
    totals: dict[str, Decimal] = {
        k: Decimal("0") for k in ("resolver", "router", "judge", "simulator")
    }
    for case in cases:
        turns = a.simulated_turns if case.simulated else len(case.turns)
        calls_per_turn = a.resolve_calls_per_turn[case.category.value]
        calls = round(turns * calls_per_turn)
        # The first call of a conversation writes the prompt cache, later calls read it.
        first = Usage(
            input_tokens=a.uncached_input_tokens,
            output_tokens=a.output_tokens,
            cache_creation_input_tokens=a.static_prefix_tokens,
        )
        later = Usage(
            input_tokens=a.uncached_input_tokens,
            output_tokens=a.output_tokens,
            cache_read_input_tokens=a.static_prefix_tokens,
        )
        totals["resolver"] += cost_of(first, pricing[RESOLVER])
        totals["resolver"] += cost_of(later, pricing[RESOLVER]) * max(calls - 1, 0)
        router = Usage(input_tokens=a.router_input_tokens, output_tokens=a.router_output_tokens)
        totals["router"] += cost_of(router, pricing[ROUTER]) * turns
        if case.expect.judge:
            judge = Usage(input_tokens=a.judge_input_tokens, output_tokens=a.judge_output_tokens)
            totals["judge"] += cost_of(judge, pricing[JUDGE])
        if case.simulated:
            sim = Usage(
                input_tokens=a.simulator_input_tokens, output_tokens=a.simulator_output_tokens
            )
            totals["simulator"] += cost_of(sim, pricing[SIMULATOR]) * (turns + 1)
    spot = Usage(input_tokens=a.judge_input_tokens, output_tokens=a.judge_output_tokens)
    totals["judge"] += cost_of(spot, pricing[JUDGE]) * a.judge_spotcheck_items
    totals["total"] = sum(totals.values(), Decimal("0"))
    totals["per_case"] = totals["total"] / max(len(cases), 1)
    return totals


def main() -> None:
    cases = load_cases()
    pricing = load_pricing(REPO_ROOT / "config" / "pricing.yaml")
    t = estimate(cases, pricing)
    print(f"{len(cases)} cases, prices from config/pricing.yaml (assumptions in evals/estimate.py)")
    for key in ("resolver", "router", "judge", "simulator", "total", "per_case"):
        print(f"  {key:10s} ${t[key]:.3f}")


if __name__ == "__main__":
    main()
