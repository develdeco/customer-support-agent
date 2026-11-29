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


def _handler_stream(fmt: logging.Formatter) -> tuple[logging.Handler, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(fmt)
    handler.addFilter(RedactingFilter())
    return handler, stream


def test_filter_keeps_args_shape_for_uvicorn_access_records() -> None:
    from uvicorn.logging import AccessFormatter

    handler, stream = _handler_stream(AccessFormatter(use_colors=False))
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/api/orders?email=maya@example.com", "1.1", 200),
        None,
    )
    handler.handle(record)
    out = stream.getvalue()
    assert "Logging error" not in out
    assert "maya@example.com" not in out
    assert "[EMAIL]" in out and '"GET /api/orders' in out and "200" in out
    assert isinstance(record.args, tuple) and record.args[4] == 200


def test_filter_redacts_dict_args_and_keeps_types() -> None:
    handler, stream = _handler_stream(logging.Formatter("%(message)s"))
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "%(who)s paid %(n)d", {"who": "a@example.com", "n": 3}, None
    )
    # LogRecord unwraps a single mapping argument itself.
    assert isinstance(record.args, dict)
    handler.handle(record)
    assert stream.getvalue().strip() == "[EMAIL] paid 3"
    assert record.args == {"who": "[EMAIL]", "n": 3}


def test_filter_redacts_traceback_with_exc_info_and_args() -> None:
    import sys

    handler, stream = _handler_stream(logging.Formatter("%(message)s"))
    try:
        raise ValueError("card 4242 4242 4242 4242")
    except ValueError:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "failed for %s", ("a@example.com",), sys.exc_info()
        )
    handler.handle(record)
    out = stream.getvalue()
    assert "a@example.com" not in out and "4242 4242" not in out
    assert "failed for [EMAIL]" in out and "Traceback" in out
