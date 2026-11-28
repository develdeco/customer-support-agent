"""Command line: `support-agent seed | serve | reset-conversations`."""

from __future__ import annotations

import argparse
import asyncio
import logging

from support_agent.config import get_settings
from support_agent.db.engine import make_engine
from support_agent.db.schema import init_schema, reset_conversations
from support_agent.retrieval.articles import load_articles
from support_agent.retrieval.factory import build_embedder
from support_agent.retrieval.index import index_articles
from support_agent.seed.load import seed_commerce

log = logging.getLogger("support_agent.cli")


async def seed() -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        await init_schema(engine)
        data = await seed_commerce(engine)
        log.info(
            "seeded %d customers, %d orders, %d refunds",
            len(data.customers),
            len(data.orders),
            len(data.refunds),
        )
        articles = load_articles(settings.help_center_dir)
        chunks = await index_articles(engine, articles, build_embedder(settings))
        log.info("indexed %d articles as %d chunks", len(articles), chunks)
    finally:
        await engine.dispose()


async def reset() -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        await reset_conversations(engine)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="support-agent")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="create schema, load commerce data, index the help center")
    sub.add_parser("reset-conversations", help="delete all conversations")
    serve = sub.add_parser("serve", help="run the API and web UI")
    serve.add_argument("--host", default="0.0.0.0")  # noqa: S104 - container entrypoint
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if args.command == "seed":
        asyncio.run(seed())
    elif args.command == "reset-conversations":
        asyncio.run(reset())
    elif args.command == "serve":
        import uvicorn

        uvicorn.run(
            "support_agent.api.main:app", host=args.host, port=args.port, reload=args.reload
        )


if __name__ == "__main__":
    main()
