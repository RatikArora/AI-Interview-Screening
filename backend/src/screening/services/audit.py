"""Who did what to which candidate's data.

Required rather than nice to have. If a hiring decision is ever challenged —
by a candidate, by a regulator, or internally — the questions asked, the report
produced, and everyone who read it have to be reconstructable. The interview
itself is already reconstructable from the event log; this covers the humans.

Deliberately never raises. An audit write failing must not fail the action it
describes, because a recruiter blocked from opening a report by a logging bug
will simply be given the data another way, and then nothing is recorded at all.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from screening.core.logging import get_logger
from screening.db.models import AuditLog, Recruiter
from screening.schemas.common import utc_now

logger = get_logger(__name__)


class Action(StrEnum):
    # Who held a session, and when. Without these the log records what was done
    # to candidate data but never who was let in to do it, which is the first
    # question asked when access is challenged.
    SIGNED_IN = "auth.signed_in"
    SIGNED_OUT = "auth.signed_out"
    SIGN_IN_REFUSED = "auth.sign_in_refused"
    ROLE_ADDED = "role.added"
    ROLES_IMPORTED = "role.imported"
    INTERVIEW_CREATED = "interview.created"
    PREPARATION_REQUEUED = "interview.preparation_requeued"
    INVITE_MINTED = "interview.invite_minted"
    INTERVIEW_VIEWED = "interview.viewed"
    REPORT_VIEWED = "report.viewed"
    RECORDING_ACCESSED = "recording.accessed"
    RESUME_EXTRACTED = "document.extracted"
    # Written with no actor: the candidate is not a user of this system, and
    # the request still has to be on the record.
    RECORDING_COPY_REQUESTED = "candidate.copy_requested"
    # The recruiter sending it, from their own account. Clears the request off
    # the console queue and puts a name and a time against the fulfilment.
    RECORDING_COPY_SENT = "candidate.copy_sent"
    CANDIDATE_INPUTS_VIEWED = "candidate.inputs_viewed"


async def record(
    db: AsyncSession,
    *,
    actor: Recruiter | None,
    action: Action,
    entity_type: str,
    entity_id: str,
    **detail: Any,
) -> None:
    """Append one entry. Committed by whatever transaction the caller owns."""
    try:
        db.add(
            AuditLog(
                actor_id=actor.id if actor else None,
                actor_email=actor.email if actor else None,
                action=action.value,
                entity_type=entity_type,
                entity_id=entity_id,
                detail=detail,
                created_at=utc_now(),
            )
        )
    except Exception as exc:
        logger.error("audit_write_failed", action=action.value, entity_id=entity_id, error=str(exc))


__all__ = ["Action", "record"]
