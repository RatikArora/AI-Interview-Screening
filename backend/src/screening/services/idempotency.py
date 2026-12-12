"""Guards against doing expensive work twice for one request.

Aimed at exactly one failure: ``task_acks_late`` means a worker that dies after
finishing a job but before acknowledging it returns that job to the queue, and
the next worker runs a second preparation for the same interview and bills for
it. The key is therefore the *delivery* — the Celery task id — not the interview.

Keying on the interview would be wrong. A recruiter deliberately re-running
preparation after fixing a bad résumé is a different request that should cost
money and produce a new blueprint.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from screening.core.logging import get_logger
from screening.db.models import IdempotencyRecord
from screening.schemas.common import utc_now

logger = get_logger(__name__)

# Long enough to outlive any retry of the same delivery, short enough that the
# table stays small.
CLAIM_TTL = timedelta(hours=24)


def claim(db: Session, key: str) -> bool:
    """Take the claim for ``key``. False means someone already holds it.

    The primary key does the work: two workers inserting the same key means one
    of them loses on the unique constraint, which is the atomicity we need
    without a lock.
    """
    try:
        with db.begin_nested():
            db.add(
                IdempotencyRecord(key=key, status="in_progress", expires_at=utc_now() + CLAIM_TTL)
            )
            db.flush()
    except IntegrityError:
        logger.info("idempotency_key_already_claimed", key=key)
        return False
    return True


def release(db: Session, key: str, *, result_ref: str | None = None) -> None:
    """Mark a claim finished, keeping it as a record that the work happened."""
    record = db.get(IdempotencyRecord, key)
    if record is not None:
        record.status = "done"
        record.result_ref = result_ref


__all__ = ["CLAIM_TTL", "claim", "release"]
