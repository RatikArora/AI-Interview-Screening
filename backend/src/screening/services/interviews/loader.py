"""Loading a blueprint for a live interview, and storing what came back.

Kept apart from the agent worker so the worker's conversational logic can be
tested without a database, and so the checks that decide whether an interview
may be conducted at all live in one auditable place.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select

from screening.core.errors import InterviewStateError, NotFoundError
from screening.core.logging import get_logger
from screening.db.models import (
    Candidate,
    Interview,
    InterviewEventRow,
    LLMCall,
    Role,
    TranscriptTurnRow,
)
from screening.db.session import AsyncSessionFactory, session_scope
from screening.domain.state_machine import EndReason
from screening.llm.pricing import estimate_realtime_cost_usd
from screening.realtime.interviewer import INSTRUCTIONS_VERSION
from screening.realtime.session import InterviewRecord
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.common import utc_now
from screening.schemas.interview_brief import render_interview_brief
from screening.schemas.profile import RoleSpec
from screening.schemas.transcript import EventType, Speaker
from screening.services.interviews.status import (
    JOINABLE,
    InterviewStatus,
    ensure_transition,
)

logger = get_logger(__name__)

# The live conversation's line on the spend ledger. It is one row per interview
# rather than one per turn, because realtime reports a running session total and
# never a per-turn breakdown.
_LIVE_PURPOSE = "live_interview"

# End reasons that mean the interview did not produce a usable interview, so it
# should not be queued for analysis.
_ABANDONED_REASONS = frozenset(
    {EndReason.CONSENT_DECLINED, EndReason.CANDIDATE_LEFT, EndReason.TECHNICAL_FAILURE}
)


def outcome_for(reason: EndReason, record: InterviewRecord) -> InterviewStatus:
    """COMPLETED (and analysed) whenever the candidate answered anything.

    An interview cut short by a dropped call or a closed tab still has answers
    worth a report; the report's coverage shows how much was assessed. Only a
    declined consent, or an ending before a single answer, is abandoned.
    """
    if reason is EndReason.CONSENT_DECLINED:
        return InterviewStatus.ABANDONED
    answered = any(turn.speaker is Speaker.CANDIDATE and turn.text.strip() for turn in record.turns)
    if reason in _ABANDONED_REASONS and not answered:
        return InterviewStatus.ABANDONED
    return InterviewStatus.COMPLETED


@dataclass(frozen=True, slots=True)
class ConductableInterview:
    blueprint: InterviewBlueprint
    # True when consent was recorded on the pre-flight screen, which is the
    # normal path. The spoken consent flow remains as a fallback so the agent
    # can never begin recording without a grant on record somewhere.
    consent_already_granted: bool
    # The conversational interviewer needs the role as advertised, so it can
    # answer a candidate's questions from it and from nothing else.
    role_spec: RoleSpec
    job_description: str
    candidate_name: str
    # Free-text the recruiter left when setting the interview up: what to
    # emphasise, what to verify, how hard to press. It already shaped the
    # prepared questions; it reaches the live interviewer too, as priorities to
    # weigh — never as something that can override the conduct rules.
    recruiter_notes: str | None


async def load_blueprint(interview_id: str) -> ConductableInterview:
    """Fetch the prepared blueprint, refusing anything not ready to be conducted.

    An interview whose preparation failed must not start, because the only
    alternative is improvising questions. One already completed must not restart,
    because it would overwrite a recording a recruiter may already have read.
    """
    async with AsyncSessionFactory() as db:
        interview = (
            await db.execute(select(Interview).where(Interview.id == interview_id))
        ).scalar_one_or_none()

        if interview is None:
            raise NotFoundError(f"interview {interview_id} does not exist")
        if interview.blueprint is None:
            raise InterviewStateError(
                f"interview {interview_id} has no blueprint; preparation has not completed"
            )
        if InterviewStatus(interview.status) not in JOINABLE:
            raise InterviewStateError(
                f"interview {interview_id} is {interview.status}, not ready to conduct"
            )

        blueprint = InterviewBlueprint.model_validate(interview.blueprint)
        consented = interview.consent_granted_at is not None

        role = (await db.execute(select(Role).where(Role.id == interview.role_id))).scalar_one()
        candidate = (
            await db.execute(select(Candidate).where(Candidate.id == interview.candidate_id))
        ).scalar_one()
        if role.role_spec is None:
            raise InterviewStateError(f"interview {interview_id} has no role specification")
        role_spec = RoleSpec.model_validate(role.role_spec)
        job_description = role.description_text or ""
        candidate_name = candidate.full_name

        # Rejoining after a dropped connection is a legal IN_PROGRESS -> IN_PROGRESS
        # transition, so started_at is only stamped the first time.
        interview.status = ensure_transition(interview.status, InterviewStatus.IN_PROGRESS)
        if interview.started_at is None:
            interview.started_at = utc_now()
        await db.commit()

    logger.info(
        "blueprint_loaded",
        interview_id=interview_id,
        sections=len(blueprint.sections),
        questions=sum(len(section.questions) for section in blueprint.sections),
        consent_on_record=consented,
    )
    return ConductableInterview(
        blueprint=blueprint,
        consent_already_granted=consented,
        role_spec=role_spec,
        job_description=job_description,
        candidate_name=candidate_name,
        recruiter_notes=render_interview_brief(
            interview.difficulty, interview.focus_areas, interview.recruiter_notes
        ),
    )


async def persist_interview_record(
    interview_id: str, record: InterviewRecord, *, audio_key: str | None = None
) -> None:
    """Store the transcript, the event log, and the outcome, in one transaction.

    Atomicity is the point. A transcript written without the status change would
    be re-conducted on the next dispatch; a status change without the transcript
    would lose the interview outright.

    Existing rows are replaced rather than appended to. A resumed interview
    carries the whole conversation, including the part recorded before the
    connection dropped, so appending would store the first half twice — which is
    exactly the bug that made a rejoined interview unreadable.
    """
    reason = record.end_reason or EndReason.TECHNICAL_FAILURE
    target = outcome_for(reason, record)

    async with AsyncSessionFactory() as db:
        interview = (
            await db.execute(select(Interview).where(Interview.id == interview_id))
        ).scalar_one_or_none()
        if interview is None:  # pragma: no cover - the job could not have started
            raise NotFoundError(f"interview {interview_id} does not exist")

        await db.execute(
            delete(TranscriptTurnRow).where(TranscriptTurnRow.interview_id == interview_id)
        )
        # AGENT_ERROR survives the replace. It is operational history rather
        # than part of the conversation, and a crash on the first attempt is
        # exactly what somebody wants to read after a rejoin succeeded — the
        # blanket delete used to erase it.
        await db.execute(
            delete(InterviewEventRow).where(
                InterviewEventRow.interview_id == interview_id,
                InterviewEventRow.type != EventType.AGENT_ERROR.value,
            )
        )
        # Replaced, not appended, for the same reason as the turns above: the
        # session usage is a running total for the whole conversation, so a
        # resumed interview writing a second row would bill the first half twice.
        await db.execute(
            delete(LLMCall).where(
                LLMCall.interview_id == interview_id, LLMCall.purpose == _LIVE_PURPOSE
            )
        )

        db.add_all(
            TranscriptTurnRow(
                interview_id=interview_id,
                speaker=turn.speaker.value,
                kind=turn.kind.value,
                text=turn.text,
                start_ms=turn.start_ms,
                end_ms=turn.end_ms,
                section_id=turn.section_id,
                question_id=turn.question_id,
                follow_up_id=turn.follow_up_id,
                confidence=turn.confidence,
                interrupted=turn.interrupted,
            )
            for turn in record.turns
        )
        db.add_all(
            InterviewEventRow(
                interview_id=interview_id,
                type=event.type.value,
                at_ms=event.at_ms,
                recorded_at=event.recorded_at,
                section_id=event.section_id,
                question_id=event.question_id,
                detail=event.detail,
            )
            for event in record.events
        )

        if record.live_usage is not None:
            usage = record.live_usage
            db.add(
                LLMCall(
                    interview_id=interview_id,
                    purpose=_LIVE_PURPOSE,
                    provider="openai",
                    model=usage.model,
                    prompt_version=INSTRUCTIONS_VERSION,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost_usd=estimate_realtime_cost_usd(usage),
                    latency_ms=record.duration_ms,
                    created_at=utc_now(),
                )
            )
        elif target is InterviewStatus.COMPLETED:
            # Only the conversational path reports usage. If the scripted one is
            # ever switched back on, its interviews would show preparation and
            # analysis alone and look like they cost a third of what they did —
            # which is the exact under-reporting this row was added to end. Say
            # so in the log rather than quietly billing nothing.
            logger.warning("live_usage_missing", interview_id=interview_id)

        # Only if the recorder actually produced one, and never overwritten by a
        # resumed session that failed to record.
        if audio_key:
            interview.audio_storage_key = audio_key

        interview.status = ensure_transition(interview.status, target)
        interview.ended_at = utc_now()
        interview.end_reason = reason.value
        interview.duration_seconds = record.duration_ms // 1000
        if record.consent_granted and interview.consent_granted_at is None:
            interview.consent_granted_at = utc_now()
            interview.consent_text_version = CONSENT_TEXT_VERSION

        await db.commit()

    logger.info(
        "interview_record_persisted",
        interview_id=interview_id,
        status=target.value,
        turns=len(record.turns),
        events=len(record.events),
        duration_seconds=record.duration_ms // 1000,
    )

    if target is InterviewStatus.COMPLETED:
        # Queued after the transaction commits, so the analysis worker cannot
        # read the interview before its transcript is there. Imported here
        # rather than at module scope: the agent process would otherwise build
        # a Celery app on every job import just to publish one message.
        from screening.workers.tasks import analyse_interview_task

        analyse_interview_task.delay(interview_id)
        logger.info("analysis_queued", interview_id=interview_id)


async def record_agent_error(
    interview_id: str, exc: BaseException, *, at_ms: int = 0, phase: str = "unknown"
) -> None:
    """Leave a durable trace of a job that died mid-interview.

    Without this the only record of a crashed agent is a stack trace on the
    worker's stderr, which is rotated away and is not attached to the interview
    it ruined. The reconciler then marks the interview abandoned ten minutes
    later and can only say the session "ended without completing" — true, and
    useless for working out why.

    Deliberately swallows its own failures. This runs on the way out of an
    already-failing job, and the original exception is the one worth raising:
    an unreachable database here must not replace a real error with a second one.
    """
    try:
        async with session_scope() as db:
            db.add(
                InterviewEventRow(
                    interview_id=interview_id,
                    type=EventType.AGENT_ERROR.value,
                    at_ms=at_ms,
                    recorded_at=utc_now(),
                    detail={
                        "phase": phase,
                        "error_type": type(exc).__name__,
                        # Bounded: some provider errors carry a whole response
                        # body, and this column is read in a list.
                        "error": str(exc)[:2000],
                    },
                )
            )
    except Exception:
        logger.exception("agent_error_not_recorded", interview_id=interview_id)


# Bumping this invalidates nothing retroactively; it records which wording a
# given candidate actually consented to. v2 added the retention period and the
# statement that the screen is never captured — bumped because a candidate
# recorded against v1 agreed to neither. v3 discloses that we notice the tab
# losing focus, which is monitoring however mild, and so cannot be silent.
CONSENT_TEXT_VERSION = "consent.v3"


__all__ = [
    "CONSENT_TEXT_VERSION",
    "load_blueprint",
    "persist_interview_record",
    "record_agent_error",
]
