"""Structured logging setup using structlog."""

from __future__ import annotations

import logging
import sys

import structlog


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog with JSON rendering for production."""
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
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
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> structlog.BoundLogger:
    """Return a bound structlog logger, configuring on first call."""
    return structlog.get_logger(name)


def bind_run_context(run_id: str, agent_name: str | None = None) -> None:
    """Bind pipeline run context so every log line carries it."""
    ctx: dict = {"run_id": run_id}
    if agent_name:
        ctx["agent"] = agent_name
    structlog.contextvars.bind_contextvars(**ctx)


def clear_run_context() -> None:
    structlog.contextvars.clear_contextvars()
