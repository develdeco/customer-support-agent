from __future__ import annotations

import io
import logging
from collections.abc import Iterator

import pytest

from support_agent.observability.logging import RedactingFilter, configure_logging


@pytest.fixture
def clean_root() -> Iterator[None]:
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    saved_lf = logging.getLogger("langfuse").level
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    logging.getLogger("langfuse").setLevel(saved_lf)


def test_filter_redacts_message_args_and_exception(clean_root: None) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    configure_logging(logging.INFO)
    log = logging.getLogger("t.redaction")
    log.info("user %s at %s", "maya@example.com", "214 Alder Street")
    try:
        raise ValueError("card 4242 4242 4242 4242")
    except ValueError:
        log.exception("failed")
    text = stream.getvalue()
    assert "maya@example.com" not in text
    assert "214 Alder" not in text
    assert "4242 4242" not in text
    assert "[EMAIL]" in text and "Traceback" in text


def test_configure_is_idempotent_and_covers_uvicorn(clean_root: None) -> None:
    uv = logging.getLogger("uvicorn.access")
    handler = logging.StreamHandler(io.StringIO())
    uv.addHandler(handler)
    try:
        configure_logging()
        configure_logging()
        assert sum(isinstance(f, RedactingFilter) for f in handler.filters) == 1
        for h in logging.getLogger().handlers:
            assert sum(isinstance(f, RedactingFilter) for f in h.filters) == 1
    finally:
        uv.removeHandler(handler)


def test_langfuse_logger_quieted(clean_root: None) -> None:
    configure_logging()
    assert logging.getLogger("langfuse").level == logging.ERROR
