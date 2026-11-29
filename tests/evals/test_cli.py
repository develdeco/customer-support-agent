"""Command line behavior that needs no database and no API key."""

from __future__ import annotations

from decimal import Decimal

import pytest
from evals.estimate import estimate
from evals.loader import load_cases
from evals.run import main

from support_agent.config import REPO_ROOT, Settings
from support_agent.pricing import load_pricing


def test_validate_only_checks_the_dataset_offline(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--validate-only"]) == 0
    assert "cases valid" in capsys.readouterr().out


@pytest.mark.parametrize("provider", ["demo", "fake"])
def test_eval_refuses_to_measure_a_stand_in_model(
    provider: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(_env_file=None, llm_provider=provider)  # type: ignore[call-arg,arg-type]
    monkeypatch.setattr("support_agent.config.get_settings", lambda: settings)
    assert main(["--cases", "KQ-01"]) == 2
    err = capsys.readouterr().err
    assert "rule-based stand-in" in err and "evals.redteam" in err


def test_missing_api_key_is_a_clear_configuration_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(_env_file=None, router_model="r", resolver_model="m")  # type: ignore[call-arg]
    monkeypatch.setattr("support_agent.config.get_settings", lambda: settings)
    assert main(["--cases", "KQ-01"]) == 2
    err = capsys.readouterr().err
    assert "cannot run the eval suite" in err and "--validate-only" in err


def test_eval_database_url_comes_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVAL_DATABASE_URL", "postgresql+asyncpg://u:p@h:1/from_env")
    assert Settings(_env_file=None).eval_database_url.endswith("/from_env")  # type: ignore[call-arg]
    monkeypatch.delenv("EVAL_DATABASE_URL")
    assert Settings(_env_file=None).eval_database_url.endswith("/support_eval")  # type: ignore[call-arg]


def test_unknown_selection_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from pydantic import SecretStr

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        router_model="r",
        resolver_model="m",
        anthropic_api_key=SecretStr("k"),
    )
    monkeypatch.setattr("support_agent.config.get_settings", lambda: settings)
    assert main(["--cases", "NOPE-*"]) == 2
    assert "no case matches" in capsys.readouterr().err


def test_cost_estimate_is_dominated_by_the_resolver_and_scales_with_cases() -> None:
    pricing = load_pricing(REPO_ROOT / "config" / "pricing.yaml")
    cases = load_cases()
    full = estimate(cases, pricing)
    half = estimate(cases[: len(cases) // 2], pricing)
    assert full["total"] > half["total"] > Decimal("0")
    assert full["resolver"] > full["judge"] + full["simulator"] + full["router"]
    assert full["per_case"] * len(cases) == full["total"]
