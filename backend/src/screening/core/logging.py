"""Structured logging.

Console rendering locally, JSON in every other environment so logs are
queryable. A request/interview id bound via ``bind_context`` propagates to
every subsequent log line on that task, which is what makes a single interview
traceable across the API, the Celery workers, and the agent process.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars

from screening.core.config import settings

# Secrets that must never reach a log sink, whatever the caller passes.
_REDACTED_KEYS = frozenset(
    {
        "api_key",
        "anthropic_api_key",
        "openai_api_key",
        "authorization",
        "secret",
        "secret_key",
        "password",
        "token",
        "access_token",
        "invite_token",
        "livekit_api_secret",
    }
)


def _redact(
    _logger: Any, _method: str, event_dict: structlog.types.EventDict
) -> structlog.types.EventDict:
    for key in list(event_dict):
        if key.lower() in _REDACTED_KEYS:
            event_dict[key] = "***"
    return event_dict


def configure_logging() -> None:
    """Route structlog through stdlib logging.

    Going through stdlib rather than printing directly means uvicorn's and
    Celery's own log records land in the same stream and the same format,
    instead of interleaving two different shapes of output.
    """
    level = settings.log_level.upper()

    # Handlers must exist before structlog binds to them.
    logging.basicConfig(format="%(message)s", stream=sys.stderr, level=level, force=True)
    for noisy in ("uvicorn.access", "botocore", "urllib3", "httpx", "asyncio", "watchfiles"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer()
        if settings.log_json or not settings.is_local
        else structlog.dev.ConsoleRenderer(colors=True)
    )

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            _redact,
            renderer,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)  # type: ignore[no-any-return]


def bind_context(**values: Any) -> None:
    """Attach ids (request_id, interview_id, candidate_id) to all later logs."""
    bind_contextvars(**values)


def clear_context() -> None:
    clear_contextvars()


__all__ = ["bind_context", "clear_context", "configure_logging", "get_logger"]
