"""Celery application.

Celery rather than Temporal for V1: the workflows here are short fan-outs with
retries, not long-running sagas, and Temporal's operational cost is not yet
earned. The migration path stays open because every task is already idempotent
and stateless — state lives in Postgres, never in the task.
"""

from __future__ import annotations

from celery import Celery

from screening.core.config import settings
from screening.core.logging import configure_logging

configure_logging()

app = Celery("screening", broker=settings.redis_url, backend=settings.redis_url)

app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Acknowledge only after completion so a worker dying mid-preparation
    # returns the job to the queue rather than dropping it.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Preparation and analysis are long; a prefetching worker would starve its
    # peers while holding jobs it has not started.
    worker_prefetch_multiplier=1,
    task_track_started=True,
    result_expires=86_400,
    task_time_limit=900,
    task_soft_time_limit=840,
    task_routes={
        "screening.preparation.*": {"queue": "preparation"},
        "screening.analysis.*": {"queue": "analysis"},
        "screening.maintenance.*": {"queue": "maintenance"},
    },
    # Retention is a legal commitment, so purging runs on a schedule rather
    # than when somebody remembers. Both are cheap and idempotent, so a missed
    # run costs nothing and a duplicate run does nothing.
    beat_schedule={
        "expire-lapsed-invites": {
            "task": "screening.maintenance.expire_invites",
            "schedule": 3600.0,
        },
        "purge-expired-candidates": {
            "task": "screening.maintenance.purge_candidates",
            "schedule": 86_400.0,
        },
        # A live job that dies before it can finish — a worker restart, a
        # deploy, an OOM, LiveKit closing the room out from under it — leaves
        # its interview stuck at IN_PROGRESS forever, with no transcript and no
        # report, and no other path back out. Every ten minutes rather than
        # hourly: the whole point is to catch these promptly, not to sit next
        # to a stuck "Interviewing" row for the better part of an hour.
        "reconcile-stalled-interviews": {
            "task": "screening.maintenance.reconcile_stalled_interviews",
            "schedule": 600.0,
        },
    },
)

app.autodiscover_tasks(["screening.workers"], related_name="tasks", force=True)


__all__ = ["app"]
