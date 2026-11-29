"""FastAPI application factory. Serves the API under /api and the built web UI at /."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from support_agent.api.routes import chat, help_center, inbox, review
from support_agent.config import Settings, get_settings
from support_agent.db.schema import init_schema
from support_agent.observability.logging import configure_logging
from support_agent.wiring import Container, build_container


def create_app(container: Container | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or (container.settings if container else get_settings())
    configure_logging("INFO")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned = app.state.container is None
        if owned:
            app.state.container = build_container(settings)
        await init_schema(app.state.container.engine)
        yield
        if owned:
            await app.state.container.aclose()

    app = FastAPI(title="Quillmoor support agent", version="0.1.0", lifespan=lifespan)
    app.state.container = container
    app.state.turn_locks = {}

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Never echo the submitted input: it may hold personal data or text that cannot be encoded.
        errors = [
            {"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")), "type": e.get("type")}
            for e in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": errors})

    app.include_router(chat.router)
    app.include_router(help_center.router)
    app.include_router(inbox.router)
    app.include_router(review.router)

    @app.get("/api/health")
    async def health() -> dict[str, str | bool]:
        # `llm` lets the UI warn when the rule-based demo model stands in for the real one.
        return {
            "status": "ok",
            "llm": settings.llm_provider,
            "tracing": settings.tracing_enabled,
        }

    if settings.web_dist_dir.is_dir():
        app.mount("/", StaticFiles(directory=settings.web_dist_dir, html=True), name="web")
    return app
