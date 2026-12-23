"""Structured logging setup using structlog."""

from __future__ import annotations

import logging
import sys

import structlog
from structlog.typing import EventDict, WrappedLogger

from reposentinel.utils.redact import redact, redact_value


class _RedactingFormatter(logging.Formatter):
    """Mask secrets in the finished line, so arguments and tracebacks are covered."""

    def __init__(self, inner: logging.Formatter) -> None:
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        return redact(self._inner.format(record))


def _redact_handlers(logger_name: str | None = None) -> None:
    for handler in logging.getLogger(logger_name).handlers:
        if not isinstance(handler.formatter, _RedactingFormatter):
            handler.setFormatter(_RedactingFormatter(handler.formatter or logging.Formatter()))


def _redact_event(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    redacted: EventDict = redact_value(dict(event_dict))
    return redacted


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog with JSON rendering for production."""
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
    )
    # uvicorn installs its own handlers; its access log contains approval tokens.
    for name in (None, "uvicorn", "uvicorn.access"):
        _redact_handlers(name)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            _redact_event,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # httpx/httpcore log the full request URL (including query-string secrets
    # like our YouTube API key) at INFO level. Under basicConfig(level=INFO)
    # that propagates straight to stdout on every single request — which is
    # exactly how the youtube_api_key ended up in plaintext in production
    # logs for months. Keep these two loggers at WARNING regardless of the
    # app's configured level so request URLs are never printed.
    # (httpx2/httpcore2 are the forks newer Google/OpenAI SDKs depend on.)
    for name in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)


def get_logger(name: str) -> structlog.BoundLogger:
    """Return a bound structlog logger, configuring on first call."""
    logger: structlog.BoundLogger = structlog.get_logger(name)
    return logger


def bind_run_context(run_id: str, agent_name: str | None = None) -> None:
    """Bind pipeline run context so every log line carries it."""
    ctx: dict[str, str] = {"run_id": run_id}
    if agent_name:
        ctx["agent"] = agent_name
    structlog.contextvars.bind_contextvars(**ctx)


def clear_run_context() -> None:
    structlog.contextvars.clear_contextvars()
