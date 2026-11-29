"""Logging setup: PII redaction on every handler, quiet Langfuse when it has no keys.

The integrator calls `configure_logging()` from the CLI and the app factory.
"""

from __future__ import annotations

import logging
import traceback

from support_agent.observability.redact import redact

_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


class RedactingFilter(logging.Filter):
    """Rewrites each record so message, traceback and stack carry no PII."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.getMessage())
            record.args = None
            if record.exc_info and not record.exc_text:
                record.exc_text = "".join(traceback.format_exception(*record.exc_info))
            if record.exc_text:
                record.exc_text = redact(record.exc_text)
            if record.stack_info:
                record.stack_info = redact(record.stack_info)
        except Exception:  # never let logging break a request
            record.msg = "[log record dropped: redaction failed]"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True


def _install(logger: logging.Logger) -> None:
    for handler in logger.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())


def configure_logging(level: int | str = logging.INFO) -> None:
    """Idempotent. Installs the redaction filter on root and uvicorn handlers."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    root.setLevel(level)
    _install(root)
    for name in _UVICORN_LOGGERS:
        _install(logging.getLogger(name))
    # Langfuse warns ("initialized without public_key") when tracing is not configured.
    logging.getLogger("langfuse").setLevel(logging.ERROR)
