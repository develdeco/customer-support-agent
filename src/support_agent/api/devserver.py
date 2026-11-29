"""Demo API server that needs no Anthropic key: `uv run python -m support_agent.api.devserver`.

Same as `LLM_PROVIDER=demo support-agent serve` but bound to 127.0.0.1 for local UI work. The
chat model is the rule-based script in `support_agent.agent.demo`; everything else is real.
"""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI

from support_agent.api.app import create_app
from support_agent.config import Settings, get_settings
from support_agent.wiring import build_container


def build_dev_app(settings: Settings | None = None) -> FastAPI:
    base = settings or get_settings()
    settings = base.model_copy(update={"llm_provider": "demo"})
    return create_app(build_container(settings))


def main() -> None:
    uvicorn.run(build_dev_app(), host="127.0.0.1", port=8000, log_level="info")


if __name__ == "__main__":
    main()
