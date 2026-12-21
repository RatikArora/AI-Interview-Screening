"""Live interview state, kept in Redis so a dropped call can be resumed.

Without this a candidate whose connection drops rejoins and is interviewed from
question one — and, worse, the second run's transcript is appended to the first,
so the stored record shows an interview that never happened.

Redis rather than Postgres because this is written after every observation and
thrown away minutes later. It is a checkpoint, not a record: Postgres holds the
transcript once the interview ends, and losing Redis costs a resume, not data.

Serialised by hand rather than by pickle: the state contains frozensets and
tuples that do not survive JSON on their own, and a checkpoint written by one
version of the code may well be read by the next one during a deploy.
"""

from __future__ import annotations

import json
from typing import Any

import redis.asyncio as redis

from screening.core.config import settings
from screening.core.logging import get_logger
from screening.domain.state_machine import EndReason, InterviewState, Phase
from screening.realtime.session import InterviewRecord
from screening.schemas.transcript import InterviewEvent, TranscriptTurn

logger = get_logger(__name__)

# Long enough to cover an over-running interview plus the reconnect window, and
# short enough that abandoned checkpoints clean themselves up.
CHECKPOINT_TTL_SECONDS = 60 * 60


# Outlives the reconciler's cutoff, so a job that died mid-call can still be
# recovered from its last turn rather than marked abandoned with nothing.
TRANSCRIPT_TTL_SECONDS = 24 * 60 * 60


def _key(interview_id: str) -> str:
    return f"interview:state:{interview_id}"


def _transcript_key(interview_id: str) -> str:
    return f"interview:transcript:{interview_id}"


def encode_record(record: InterviewRecord) -> str:
    return json.dumps(
        {
            "turns": [turn.model_dump(mode="json") for turn in record.turns],
            "events": [event.model_dump(mode="json") for event in record.events],
            "consent_granted": record.consent_granted,
            "duration_ms": record.duration_ms,
        }
    )


def decode_record(payload: str) -> InterviewRecord:
    raw = json.loads(payload)
    record = InterviewRecord(
        turns=[TranscriptTurn.model_validate(t) for t in raw["turns"]],
        events=[InterviewEvent.model_validate(e) for e in raw["events"]],
        consent_granted=raw["consent_granted"],
    )
    return record


def _client() -> redis.Redis:
    return redis.from_url(settings.redis_url, decode_responses=True)


def encode_state(state: InterviewState) -> dict[str, Any]:
    return {
        "blueprint_id": state.blueprint_id,
        "phase": state.phase.value,
        "section_index": state.section_index,
        "question_index": state.question_index,
        "current_question_id": state.current_question_id,
        "current_section_id": state.current_section_id,
        "follow_ups_asked_here": state.follow_ups_asked_here,
        "asked_follow_up_ids": sorted(state.asked_follow_up_ids),
        "asked_question_ids": list(state.asked_question_ids),
        "shed_question_ids": list(state.shed_question_ids),
        "elapsed_ms": state.elapsed_ms,
        "consent_granted": state.consent_granted,
        "time_warning_given": state.time_warning_given,
        "end_reason": state.end_reason.value if state.end_reason else None,
    }


def decode_state(raw: dict[str, Any]) -> InterviewState:
    return InterviewState(
        blueprint_id=raw["blueprint_id"],
        phase=Phase(raw["phase"]),
        section_index=raw["section_index"],
        question_index=raw["question_index"],
        current_question_id=raw["current_question_id"],
        current_section_id=raw["current_section_id"],
        follow_ups_asked_here=raw["follow_ups_asked_here"],
        asked_follow_up_ids=frozenset(raw["asked_follow_up_ids"]),
        asked_question_ids=tuple(raw["asked_question_ids"]),
        shed_question_ids=tuple(raw["shed_question_ids"]),
        elapsed_ms=raw["elapsed_ms"],
        consent_granted=raw["consent_granted"],
        time_warning_given=raw["time_warning_given"],
        end_reason=EndReason(raw["end_reason"]) if raw["end_reason"] else None,
    )


async def save(interview_id: str, state: InterviewState, record: InterviewRecord) -> None:
    """Checkpoint after every observation. Failure is logged, never raised.

    A Redis blip must not end an interview that is otherwise going fine; the
    cost of a lost checkpoint is a resume that starts further back, which is
    strictly better than dropping the call the candidate is currently on.
    """
    payload = json.dumps(
        {
            "state": encode_state(state),
            "turns": [turn.model_dump(mode="json") for turn in record.turns],
            "events": [event.model_dump(mode="json") for event in record.events],
            "consent_granted": record.consent_granted,
        }
    )
    try:
        client = _client()
        try:
            await client.set(_key(interview_id), payload, ex=CHECKPOINT_TTL_SECONDS)
        finally:
            await client.aclose()
    except Exception as exc:
        logger.warning("checkpoint_write_failed", interview_id=interview_id, error=str(exc))


async def load(interview_id: str) -> tuple[InterviewState, InterviewRecord] | None:
    """Restore a checkpoint, or None to start fresh."""
    try:
        client = _client()
        try:
            payload = await client.get(_key(interview_id))
        finally:
            await client.aclose()
    except Exception as exc:
        logger.warning("checkpoint_read_failed", interview_id=interview_id, error=str(exc))
        return None

    if not payload:
        return None

    try:
        raw = json.loads(payload)
        state = decode_state(raw["state"])
        record = InterviewRecord(
            turns=[TranscriptTurn.model_validate(t) for t in raw["turns"]],
            events=[InterviewEvent.model_validate(e) for e in raw["events"]],
            consent_granted=raw["consent_granted"],
        )
    # A checkpoint written by an incompatible version is not worth failing an
    # interview over. Start fresh and say so.
    except Exception as exc:
        logger.warning("checkpoint_unreadable", interview_id=interview_id, error=str(exc))
        return None

    logger.info(
        "checkpoint_restored",
        interview_id=interview_id,
        phase=state.phase.value,
        turns=len(record.turns),
        elapsed_ms=state.elapsed_ms,
    )
    return state, record


async def save_transcript(interview_id: str, record: InterviewRecord) -> None:
    """Checkpoint the conversation after every turn. Failure is logged, never raised."""
    try:
        client = _client()
        try:
            await client.set(
                _transcript_key(interview_id), encode_record(record), ex=TRANSCRIPT_TTL_SECONDS
            )
        finally:
            await client.aclose()
    except Exception as exc:
        logger.warning("transcript_checkpoint_failed", interview_id=interview_id, error=str(exc))


def load_transcript_sync(interview_id: str) -> InterviewRecord | None:
    """The last checkpointed conversation, for the reconciler (which runs in Celery, not async)."""
    import redis as sync_redis

    try:
        client = sync_redis.from_url(settings.redis_url, decode_responses=True)
        try:
            payload = client.get(_transcript_key(interview_id))
        finally:
            client.close()
        return decode_record(str(payload)) if payload else None
    except Exception as exc:
        logger.warning(
            "transcript_checkpoint_unreadable", interview_id=interview_id, error=str(exc)
        )
        return None


async def clear(interview_id: str) -> None:
    try:
        client = _client()
        try:
            await client.delete(_key(interview_id), _transcript_key(interview_id))
        finally:
            await client.aclose()
    except Exception as exc:
        logger.warning("checkpoint_clear_failed", interview_id=interview_id, error=str(exc))


__all__ = [
    "CHECKPOINT_TTL_SECONDS",
    "TRANSCRIPT_TTL_SECONDS",
    "clear",
    "decode_record",
    "decode_state",
    "encode_record",
    "encode_state",
    "load",
    "load_transcript_sync",
    "save",
    "save_transcript",
]
