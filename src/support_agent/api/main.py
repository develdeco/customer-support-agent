"""ASGI entrypoint: `uvicorn support_agent.api.main:app`."""

from support_agent.api.app import create_app

app = create_app()
