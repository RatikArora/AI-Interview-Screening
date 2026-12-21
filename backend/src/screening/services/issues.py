"""The issues tracker: everything that went wrong, in one place.

Failures used to be scattered across log lines in four processes: a recording
that never started, an interviewer that never joined, a candidate whose
microphone was busy. Each one is now also written here, so the Operations page
can show them the moment they happen, grouped so a repeating failure appears
once with a count.

Recording an issue must never be what breaks a request or an interview, so
`record_issue` swallows its own failures and only logs them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from screening.core.config import settings
from screening.core.logging import get_logger
from screening.db.models import Issue
from screening.schemas.common import utc_now

logger = get_logger(__name__)

Severity = Literal["error", "warning"]
Source = Literal["backend", "agent", "browser"]

MAX_MESSAGE_CHARS = 500

# Plain-English titles for the Operations page. A kind missing here is shown
# with a title derived from its name, so a new kind never breaks the page.
TITLES: dict[str, str] = {
    "recording_start_failed": "Recording failed to start",
    "interviewer_dispatch_failed": "Interviewer could not be started",
    "interviewer_join_timeout": "Interviewer never joined the call",
    "agent_error": "Voice agent error",
    "conversation_hard_timeout": "Interview hit its hard time limit",
    "goodbye_not_drained": "Goodbye was cut off",
    "session_close_timed_out": "Voice session did not close cleanly",
    "candidate_left": "Candidate left mid-interview",
    "media_unavailable": "Candidate's camera or microphone unavailable",
    "join_failed": "Candidate could not join",
    "browser_error": "Error in the candidate's browser",
    "console_error": "Error in the recruiter console",
    "provider_key_invalid": "API key rejected (invalid, revoked or expired)",
    "provider_out_of_credit": "Provider account out of credit or over its limit",
    "llm_provider_error": "Model provider call failed",
    "llm_output_invalid": "Model output failed validation (retried)",
    "llm_output_rejected": "Model output still invalid after every retry",
    "server_error": "Unexpected server error",
    "storage_unreachable": "Recording storage unreachable",
    "livekit_unreachable": "LiveKit voice server unreachable or key rejected",
    "preparation_failed": "Interview preparation failed",
    "analysis_failed": "Report generation failed",
}


def classify_provider_error(error: str) -> str:
    """Which kind of provider failure this is, from the provider's own words."""
    text = error.lower()
    if any(
        marker in text
        for marker in (
            "401",
            "invalid_api_key",
            "invalid x-api-key",
            "incorrect api key",
            "authentication",
            "unauthorized",
            "revoked",
            "expired",
        )
    ):
        return "provider_key_invalid"
    if any(
        marker in text
        for marker in ("insufficient_quota", "credit", "billing", "quota", "spend limit")
    ):
        return "provider_out_of_credit"
    return "llm_provider_error"


# Kinds a browser may report. Anything else from a browser is filed under the
# generic kind, so an outside caller cannot invent categories.
BROWSER_KINDS = frozenset(
    {"browser_error", "media_unavailable", "interviewer_join_timeout", "join_failed"}
)
CONSOLE_KINDS = frozenset({"console_error"})


# Its own engine, without a pool. Issues are written from the API, the voice
# agent and Celery tasks that each run `asyncio.run` per task; a pooled
# connection opened on one event loop cannot be reused on the next. A fresh
# connection per issue is cheap at this volume and safe on any loop.
_engine = create_async_engine(settings.database_url, poolclass=NullPool)
_sessions = async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    async with _sessions() as db:
        yield db
        await db.commit()


def title_for(kind: str) -> str:
    return TITLES.get(kind, kind.replace("_", " ").capitalize())


def clip(message: str) -> str:
    text = " ".join(message.split())
    return text if len(text) <= MAX_MESSAGE_CHARS else text[: MAX_MESSAGE_CHARS - 1] + "…"


# Switched off by the test suite, so tests that exercise failure paths never
# write into whatever database the developer's .env points at.
ENABLED = True


async def record_issue(
    kind: str,
    message: str,
    *,
    severity: Severity = "error",
    source: Source = "backend",
    interview_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Write one issue. Never raises."""
    if not ENABLED:
        return
    try:
        async with session_scope() as db:
            db.add(
                Issue(
                    kind=kind[:60],
                    severity=severity,
                    source=source,
                    message=clip(message) or "no detail",
                    interview_id=interview_id,
                    detail=detail or {},
                    created_at=utc_now(),
                )
            )
    except Exception as exc:
        logger.warning("issue_not_recorded", kind=kind, error=str(exc))


@dataclass(frozen=True, slots=True)
class IssueGroupRow:
    kind: str
    title: str
    severity: str
    source: str
    message: str
    count: int
    first_seen: datetime
    last_seen: datetime
    interview_id: str | None


async def grouped_issues(db: Any, *, days: int, limit: int = 100) -> list[IssueGroupRow]:
    """Issues from the last `days`, grouped by kind and message, newest first."""
    since = utc_now() - timedelta(days=days)
    groups = (
        await db.execute(
            select(
                Issue.kind,
                Issue.message,
                func.count().label("count"),
                func.min(Issue.created_at).label("first_seen"),
                func.max(Issue.created_at).label("last_seen"),
                # "error" sorts before "warning", so min() keeps the worse one.
                func.min(Issue.severity).label("severity"),
                func.max(Issue.source).label("source"),
                func.array_agg(aggregate_order_by(Issue.interview_id, Issue.created_at.desc()))[
                    1
                ].label("interview_id"),
            )
            .where(Issue.created_at >= since)
            .group_by(Issue.kind, Issue.message)
            .order_by(func.max(Issue.created_at).desc())
            .limit(limit)
        )
    ).all()

    return [
        IssueGroupRow(
            kind=group.kind,
            title=title_for(group.kind),
            severity=group.severity,
            source=group.source,
            message=group.message,
            count=group.count,
            first_seen=group.first_seen,
            last_seen=group.last_seen,
            interview_id=group.interview_id,
        )
        for group in groups
    ]


__all__ = [
    "BROWSER_KINDS",
    "CONSOLE_KINDS",
    "IssueGroupRow",
    "classify_provider_error",
    "clip",
    "grouped_issues",
    "record_issue",
    "title_for",
]
