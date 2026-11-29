"""Runtime configuration, read from the environment (and `.env` in development).

Model IDs have no defaults in code: they must come from the environment
(see `.env.example`). `Settings.require_models()` fails fast when they are
missing and a real model client is about to be built.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- infrastructure -------------------------------------------------
    database_url: str = "postgresql+asyncpg://support:support@localhost:55432/support"
    eval_database_url: str = "postgresql+asyncpg://support:support@localhost:55432/support_eval"

    # --- models (IDs only from env) --------------------------------------
    llm_provider: Literal["anthropic", "demo", "fake"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    router_model: str | None = None
    resolver_model: str | None = None
    judge_model: str | None = None
    simulator_model: str | None = None
    router_effort: Effort = "low"
    resolver_effort: Effort = "medium"
    resolver_max_tokens: int = 8000
    router_max_tokens: int = 1024
    llm_timeout_seconds: float = 90.0
    pricing_file: Path = REPO_ROOT / "config" / "pricing.yaml"

    # --- agent loop ------------------------------------------------------
    max_agent_steps: int = 8
    tool_timeout_seconds: float = 10.0
    tool_retry_backoff_seconds: float = 0.5

    # --- policy knobs (see docs/domain.md) --------------------------------
    refund_auto_approve_limit: Decimal = Decimal("150.00")

    # --- retrieval -------------------------------------------------------
    embedder: Literal["fastembed", "hash"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    reranker: Literal["none", "fastembed"] = "none"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    fastembed_cache_dir: Path | None = None
    help_center_dir: Path = REPO_ROOT / "data" / "help_center"

    # --- tracing (all optional: tracing is a no-op without them) ---------
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str | None = None
    langfuse_project_id: str | None = None

    # --- demo auth -------------------------------------------------------
    demo_auth_secret: SecretStr = Field(default=SecretStr("dev-only-demo-secret-change-me"))
    web_dist_dir: Path = REPO_ROOT / "web" / "dist"

    def require_models(self) -> tuple[str, str]:
        """Return (router_model, resolver_model) or raise a clear error."""
        missing = [
            name
            for name, value in (
                ("ROUTER_MODEL", self.router_model),
                ("RESOLVER_MODEL", self.resolver_model),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(
                f"Missing model configuration: {', '.join(missing)}. "
                "Set them in the environment or .env (see .env.example). To only click through "
                "the product without a key, set LLM_PROVIDER=demo (a rule-based stand-in; "
                "not for evals)."
            )
        assert self.router_model and self.resolver_model
        return self.router_model, self.resolver_model

    @property
    def tracing_enabled(self) -> bool:
        return bool(
            self.langfuse_public_key and self.langfuse_secret_key and self.langfuse_base_url
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
