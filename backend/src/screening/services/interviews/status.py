"""The interview lifecycle.

Stored as a string column rather than a database enum, so adding a state is a
code change instead of a migration. The trade-off is that the database will not
reject a bad value, which is why every write goes through ``ensure_transition``.

    draft ──> preparing ──> ready ──> in_progress ──> completed ──> analysed
                  │            │           │
                  └──> failed  └──> expired└──> abandoned
"""

from __future__ import annotations

from enum import StrEnum

from screening.core.errors import InterviewStateError


class InterviewStatus(StrEnum):
    DRAFT = "draft"
    PREPARING = "preparing"
    # Blueprint exists and has been validated; the candidate may join.
    READY = "ready"
    IN_PROGRESS = "in_progress"
    # Conducted, transcript stored, awaiting analysis.
    COMPLETED = "completed"
    # Report generated and available to the recruiter.
    ANALYSED = "analysed"
    # Preparation failed; recoverable by retrying.
    FAILED = "failed"
    # The invite lapsed before the candidate joined.
    EXPIRED = "expired"
    # Started but never finished: declined consent, dropped out, or aborted.
    ABANDONED = "abandoned"


_ALLOWED: dict[InterviewStatus, frozenset[InterviewStatus]] = {
    # DRAFT -> FAILED covers an interview that was created but could not be
    # queued: the row exists, no worker will ever see it, and leaving it in
    # DRAFT makes it indistinguishable from one that is about to start.
    InterviewStatus.DRAFT: frozenset(
        {InterviewStatus.PREPARING, InterviewStatus.EXPIRED, InterviewStatus.FAILED}
    ),
    InterviewStatus.PREPARING: frozenset({InterviewStatus.READY, InterviewStatus.FAILED}),
    InterviewStatus.READY: frozenset(
        {InterviewStatus.IN_PROGRESS, InterviewStatus.EXPIRED, InterviewStatus.PREPARING}
    ),
    # Re-entering IN_PROGRESS is legitimate: a candidate whose connection drops
    # rejoins the same interview rather than starting a new one.
    InterviewStatus.IN_PROGRESS: frozenset(
        {InterviewStatus.IN_PROGRESS, InterviewStatus.COMPLETED, InterviewStatus.ABANDONED}
    ),
    InterviewStatus.COMPLETED: frozenset({InterviewStatus.ANALYSED}),
    InterviewStatus.ANALYSED: frozenset(),
    InterviewStatus.FAILED: frozenset({InterviewStatus.PREPARING}),
    InterviewStatus.EXPIRED: frozenset({InterviewStatus.PREPARING}),
    InterviewStatus.ABANDONED: frozenset({InterviewStatus.COMPLETED, InterviewStatus.PREPARING}),
}

# Statuses from which a candidate may legitimately be let into a room.
JOINABLE = frozenset({InterviewStatus.READY, InterviewStatus.IN_PROGRESS})


def ensure_transition(current: str, target: InterviewStatus) -> InterviewStatus:
    """Validate a status change, raising rather than silently corrupting state.

    Guards against the two failures that matter: re-conducting an interview that
    already has a recording, and analysing one that was never conducted.
    """
    try:
        now = InterviewStatus(current)
    except ValueError as exc:
        raise InterviewStateError(f"unknown interview status in database: {current!r}") from exc

    if target not in _ALLOWED[now]:
        raise InterviewStateError(
            f"cannot move an interview from {now.value} to {target.value}",
            context={"from": now.value, "to": target.value},
        )
    return target


__all__ = ["JOINABLE", "InterviewStatus", "ensure_transition"]
