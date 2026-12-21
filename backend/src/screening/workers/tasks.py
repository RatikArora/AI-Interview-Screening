"""Background tasks.

Preparation is the only expensive, non-repeatable work in V1, so this module is
where the interview lifecycle actually moves: an interview enters as DRAFT and
leaves as READY or FAILED, never as anything in between. A crash mid-run leaves
it PREPARING, which is visible and retryable, rather than silently half-prepared.

The pipeline itself is async and touches no database; the task owns both the
event loop and the transaction so the pipeline stays testable without either.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from celery import Task
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from screening.core.config import settings
from screening.core.errors import AnalysisError, InterviewStateError
from screening.core.logging import bind_context, get_logger
from screening.db.models import (
    Candidate,
    CompetencyResult,
    GraphEdgeRow,
    GraphNodeRow,
    Interview,
    InterviewEventRow,
    LLMCall,
    Report,
    Role,
    TranscriptTurnRow,
)
from screening.db.session import sync_session_scope
from screening.llm.base import CallRecord, CostBudget
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.common import utc_now
from screening.schemas.interview_brief import render_interview_brief
from screening.schemas.profile import RoleSpec
from screening.schemas.transcript import (
    EventType,
    InterviewEvent,
    Speaker,
    TranscriptTurn,
    TurnKind,
)
from screening.services import idempotency
from screening.services.analysis import AnalysisInput, AnalysisResult, analyse_interview
from screening.services.interviews.status import InterviewStatus, ensure_transition
from screening.services.issues import record_issue
from screening.services.preparation import PreparationInput, prepare_interview

# Bound to our Celery app rather than declared with @shared_task. shared_task
# resolves against whatever app happens to be current, which in the API process
# is Celery's default — so enqueueing silently published to amqp://localhost
# instead of Redis. Importing the app makes the broker explicit at both ends.
from screening.workers.app import app

logger = get_logger(__name__)


def _record_rows(interview_id: str, records: list[CallRecord]) -> list[LLMCall]:
    """The spend ledger. Written even for a run that later fails to compile."""
    return [
        LLMCall(
            interview_id=interview_id,
            purpose=record.purpose,
            provider=record.provider,
            model=record.model,
            prompt_version=record.prompt_version,
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            cost_usd=record.cost_usd,
            latency_ms=record.latency_ms,
            attempts=record.attempts,
            status=record.status,
            error=record.error,
            created_at=utc_now(),
        )
        for record in records
    ]


def _load(db: Session, interview_id: str) -> tuple[Interview, Candidate, Role]:
    interview = db.execute(
        select(Interview).where(Interview.id == interview_id)
    ).scalar_one_or_none()
    if interview is None:
        raise LookupError(f"interview {interview_id} does not exist")
    candidate = db.get(Candidate, interview.candidate_id)
    role = db.get(Role, interview.role_id)
    if candidate is None or role is None:  # pragma: no cover - FKs forbid this
        raise LookupError(f"interview {interview_id} is missing its candidate or role")
    return interview, candidate, role


@app.task(name="screening.preparation.prepare", max_retries=0, bind=True)
def prepare_interview_task(self: Task, interview_id: str) -> dict[str, object]:
    """Produce and store the blueprint for one interview.

    Deliberately not auto-retried: a failure here is almost always a bad résumé
    parse or an exhausted budget, and both would fail again identically while
    billing a second time. A recruiter retries explicitly once the input is fixed.
    """
    bind_context(interview_id=interview_id)

    with sync_session_scope() as db:
        if not idempotency.claim(db, f"prepare:{self.request.id}"):
            return {"interview_id": interview_id, "status": "already_running"}

    with sync_session_scope() as db:
        interview, candidate, role = _load(db, interview_id)
        interview.status = ensure_transition(interview.status, InterviewStatus.PREPARING)
        interview.preparation_error = None
        request = PreparationInput(
            interview_id=interview_id,
            resume_text=candidate.resume_text or "",
            job_description=role.description_text,
            role_title=role.title,
            total_minutes=interview.scheduled_minutes,
            # The difficulty dial and focus tags fold into the same brief the
            # free note already used, so preparation keeps taking one string.
            recruiter_notes=render_interview_brief(
                interview.difficulty, interview.focus_areas, interview.recruiter_notes
            ),
            github_url=candidate.github_url,
            # Only for a registry role. An ad-hoc role belongs to this one
            # interview, so there is nothing on file to reuse — and a role whose
            # description was edited had its spec cleared, which is what makes
            # this safe to trust rather than merely present.
            known_role_spec=(
                RoleSpec.model_validate(role.role_spec)
                if role.in_registry and role.role_spec
                else None
            ),
        )

    # Owned here rather than inside the pipeline so a run that raises still
    # yields its spend: the money is gone either way.
    budget = CostBudget(limit_usd=settings.max_prep_cost_usd, purpose="preparation")
    try:
        result = asyncio.run(prepare_interview(request, budget=budget))
    except Exception as exc:
        logger.exception("preparation_failed", interview_id=interview_id)
        asyncio.run(
            record_issue(
                "preparation_failed", f"{type(exc).__name__}: {exc}", interview_id=interview_id
            )
        )
        with sync_session_scope() as db:
            interview, _, _ = _load(db, interview_id)
            interview.status = ensure_transition(interview.status, InterviewStatus.FAILED)
            interview.preparation_error = f"{type(exc).__name__}: {exc}"[:2000]
            db.add_all(_record_rows(interview_id, budget.records))
        raise

    with sync_session_scope() as db:
        interview, candidate, role = _load(db, interview_id)
        interview.blueprint = result.blueprint.model_dump(mode="json")
        interview.blueprint_schema_version = result.blueprint.schema_version
        interview.prepared_at = utc_now()
        interview.status = ensure_transition(interview.status, InterviewStatus.READY)
        candidate.profile = result.profile.model_dump(mode="json")
        role.role_spec = result.role_spec.model_dump(mode="json")
        db.add_all(_record_rows(interview_id, result.call_records))

    logger.info(
        "preparation_stored",
        interview_id=interview_id,
        sections=len(result.blueprint.sections),
        questions=sum(len(s.questions) for s in result.blueprint.sections),
        cost_usd=round(result.total_cost_usd, 4),
    )
    return {
        "interview_id": interview_id,
        "status": InterviewStatus.READY.value,
        "cost_usd": round(result.total_cost_usd, 4),
    }


@app.task(name="screening.analysis.analyse", max_retries=0, bind=True)
def analyse_interview_task(self: Task, interview_id: str) -> dict[str, object]:
    """Turn a conducted interview into a recruiter report.

    Reads the transcript back out of the database rather than taking it from
    the agent: the report's evidence spans cite persisted turn ids, so the
    analysis has to see exactly the rows a recruiter will later click on.
    """
    bind_context(interview_id=interview_id)

    with sync_session_scope() as db:
        if not idempotency.claim(db, f"analyse:{self.request.id}"):
            return {"interview_id": interview_id, "status": "already_running"}

    with sync_session_scope() as db:
        interview, candidate, role = _load(db, interview_id)
        if InterviewStatus(interview.status) is not InterviewStatus.COMPLETED:
            raise InterviewStateError(
                f"interview {interview_id} is {interview.status}, not ready to analyse"
            )
        if interview.blueprint is None or role.role_spec is None:
            raise AnalysisError(f"interview {interview_id} is missing its preparation artefacts")

        request = AnalysisInput(
            interview_id=interview_id,
            candidate_name=candidate.full_name,
            role_spec=RoleSpec.model_validate(role.role_spec),
            blueprint=InterviewBlueprint.model_validate(interview.blueprint),
            turns=[_turn_from_row(row) for row in _ordered_turns(db, interview_id)],
            events=[_event_from_row(row) for row in _ordered_events(db, interview_id)],
            duration_seconds=interview.duration_seconds or 0,
        )

    budget = CostBudget(limit_usd=settings.max_analysis_cost_usd, purpose="analysis", max_calls=40)
    try:
        result = asyncio.run(analyse_interview(request, budget=budget))
    except Exception as exc:
        # Recorded rather than only logged. A raised exception disappears into
        # the worker log and leaves the interview at COMPLETED, which the
        # console can only show as "analysing" — forever, with nothing to read
        # and nothing to retry.
        logger.exception("analysis_failed", interview_id=interview_id)
        asyncio.run(
            record_issue(
                "analysis_failed", f"{type(exc).__name__}: {exc}", interview_id=interview_id
            )
        )
        with sync_session_scope() as db:
            interview, _, _ = _load(db, interview_id)
            interview.analysis_error = f"{type(exc).__name__}: {exc}"[:2000]
            interview.analysis_failed_at = utc_now()
            db.add_all(_record_rows(interview_id, budget.records))
        raise

    with sync_session_scope() as db:
        interview, _, _ = _load(db, interview_id)
        _store_report(db, interview_id, result)
        interview.status = ensure_transition(interview.status, InterviewStatus.ANALYSED)
        interview.analysis_error = None
        interview.analysis_failed_at = None
        db.add_all(_record_rows(interview_id, result.call_records))

    logger.info(
        "analysis_stored",
        interview_id=interview_id,
        competencies=len(result.report.competencies),
        cost_usd=round(result.total_cost_usd, 4),
    )
    return {
        "interview_id": interview_id,
        "status": InterviewStatus.ANALYSED.value,
        "cost_usd": round(result.total_cost_usd, 4),
    }


@app.task(name="screening.analysis.analyse_deep", max_retries=0, bind=True)
def deep_analyse_interview_task(self: Task, interview_id: str) -> dict[str, object]:
    """Re-analyse a conducted interview at depth, storing a second 'deep' report.

    Runs only once the standard report exists (status ANALYSED). It never touches
    the interview status or the standard report's success flags — a deep run that
    fails leaves the standard report exactly as it was, logs and bills its spend,
    and raises so the worker records the failure. The recruiter simply sees no
    deep report and can run it again.
    """
    bind_context(interview_id=interview_id)

    with sync_session_scope() as db:
        if not idempotency.claim(db, f"analyse_deep:{self.request.id}"):
            return {"interview_id": interview_id, "status": "already_running"}

    with sync_session_scope() as db:
        interview, candidate, role = _load(db, interview_id)
        if InterviewStatus(interview.status) is not InterviewStatus.ANALYSED:
            raise InterviewStateError(
                f"interview {interview_id} is {interview.status}; a deep re-analysis needs a "
                "completed standard report first"
            )
        if interview.blueprint is None or role.role_spec is None:
            raise AnalysisError(f"interview {interview_id} is missing its preparation artefacts")

        request = AnalysisInput(
            interview_id=interview_id,
            candidate_name=candidate.full_name,
            role_spec=RoleSpec.model_validate(role.role_spec),
            blueprint=InterviewBlueprint.model_validate(interview.blueprint),
            turns=[_turn_from_row(row) for row in _ordered_turns(db, interview_id)],
            events=[_event_from_row(row) for row in _ordered_events(db, interview_id)],
            duration_seconds=interview.duration_seconds or 0,
        )

    budget = CostBudget(
        limit_usd=settings.max_deep_analysis_cost_usd, purpose="deep_analysis", max_calls=64
    )
    try:
        result = asyncio.run(analyse_interview(request, budget=budget, deep=True))
    except Exception as exc:
        logger.exception("deep_analysis_failed", interview_id=interview_id)
        asyncio.run(
            record_issue(
                "analysis_failed", f"{type(exc).__name__}: {exc}", interview_id=interview_id
            )
        )
        with sync_session_scope() as db:
            db.add_all(_record_rows(interview_id, budget.records))
        raise

    with sync_session_scope() as db:
        _store_report(db, interview_id, result, kind="deep")
        db.add_all(_record_rows(interview_id, result.call_records))

    logger.info(
        "deep_analysis_stored",
        interview_id=interview_id,
        competencies=len(result.report.competencies),
        cost_usd=round(result.total_cost_usd, 4),
    )
    return {
        "interview_id": interview_id,
        "status": "deep_analysed",
        "cost_usd": round(result.total_cost_usd, 4),
    }


def _ordered_turns(db: Session, interview_id: str) -> list[TranscriptTurnRow]:
    return list(
        db.execute(
            select(TranscriptTurnRow)
            .where(TranscriptTurnRow.interview_id == interview_id)
            .order_by(TranscriptTurnRow.start_ms)
        ).scalars()
    )


def _ordered_events(db: Session, interview_id: str) -> list[InterviewEventRow]:
    return list(
        db.execute(
            select(InterviewEventRow)
            .where(InterviewEventRow.interview_id == interview_id)
            .order_by(InterviewEventRow.at_ms)
        ).scalars()
    )


def _turn_from_row(row: TranscriptTurnRow) -> TranscriptTurn:
    """The row id becomes the turn id, because that is what evidence cites."""
    return TranscriptTurn(
        id=row.id,
        speaker=Speaker(row.speaker),
        kind=TurnKind(row.kind),
        text=row.text,
        start_ms=row.start_ms,
        end_ms=row.end_ms,
        section_id=row.section_id,
        question_id=row.question_id,
        follow_up_id=row.follow_up_id,
        confidence=row.confidence,
        interrupted=row.interrupted,
    )


def _event_from_row(row: InterviewEventRow) -> InterviewEvent:
    return InterviewEvent(
        id=row.id,
        type=EventType(row.type),
        at_ms=row.at_ms,
        recorded_at=row.recorded_at,
        section_id=row.section_id,
        question_id=row.question_id,
        detail=row.detail,
    )


def _store_report(
    db: Session, interview_id: str, result: AnalysisResult, *, kind: str = "standard"
) -> None:
    """Report, flattened competencies and graph, in one transaction.

    Competencies are duplicated out of the report JSONB because they are what
    analytics queries across interviews; the report blob is only ever read whole.

    ``kind`` is "standard" for the automatic pass and "deep" for the re-analysis.
    The deep report is stored as a report row only — the flattened
    competency/graph tables are keyed per interview, not per kind, so re-writing
    them from the deep pass would collide with the standard pass's rows and, more
    to the point, analytics wants one canonical row per interview, not two. Both
    reports are read whole from their JSONB payload, so the deep report loses
    nothing by skipping the flatten. A deep re-run replaces its own prior row.
    """
    report = result.report
    # Replace any prior report of this kind, so both the standard retry and a
    # deep re-run are idempotent rather than colliding with the unique
    # constraint on (interview_id, kind).
    db.execute(delete(Report).where(Report.interview_id == interview_id, Report.kind == kind))
    db.add(
        Report(
            interview_id=interview_id,
            kind=kind,
            schema_version=report.schema_version,
            payload=report.model_dump(mode="json"),
            model=report.generation.model if report.generation else "unknown",
            prompt_version=report.generation.prompt_version if report.generation else "unknown",
            cost_usd=result.total_cost_usd,
        )
    )

    # Only the standard pass owns the flattened analytics rows (keyed per
    # interview, not per kind). The deep report is read whole from its payload
    # and never flattened, so re-running it leaves these untouched.
    if kind != "standard":
        return

    db.execute(delete(CompetencyResult).where(CompetencyResult.interview_id == interview_id))
    db.execute(delete(GraphEdgeRow).where(GraphEdgeRow.interview_id == interview_id))
    db.execute(delete(GraphNodeRow).where(GraphNodeRow.interview_id == interview_id))
    db.flush()

    db.add_all(
        CompetencyResult(
            interview_id=interview_id,
            competency_id=observation.competency_id,
            competency_name=observation.competency_name,
            level=observation.level.value,
            confidence=observation.confidence.value,
            summary=observation.summary,
            evidence=[span.model_dump(mode="json") for span in observation.evidence],
        )
        for observation in report.competencies
    )
    db.add_all(
        GraphNodeRow(
            id=node.id,
            interview_id=interview_id,
            type=node.type.value,
            label=node.label,
            properties=node.properties,
        )
        for node in result.graph.nodes
    )
    # Flushed before the edges so their foreign keys resolve.
    db.flush()
    db.add_all(
        GraphEdgeRow(
            id=edge.id,
            interview_id=interview_id,
            type=edge.type.value,
            source_id=edge.source_id,
            target_id=edge.target_id,
            confidence=edge.confidence.value,
            evidence=[span.model_dump(mode="json") for span in edge.evidence],
        )
        for edge in result.graph.edges
    )


@app.task(name="screening.maintenance.expire_invites")
def expire_lapsed_invites() -> dict[str, int]:
    """Move interviews whose invite has lapsed out of READY.

    Without this an unused interview sits in READY forever, indistinguishable
    in a recruiter's list from one a candidate is about to take.
    """
    now = utc_now()
    with sync_session_scope() as db:
        lapsed = list(
            db.execute(
                select(Interview).where(
                    Interview.status == InterviewStatus.READY.value,
                    Interview.invite_expires_at.is_not(None),
                    Interview.invite_expires_at < now,
                )
            ).scalars()
        )
        for interview in lapsed:
            interview.status = ensure_transition(interview.status, InterviewStatus.EXPIRED)

    if lapsed:
        logger.info("invites_expired", count=len(lapsed))
    return {"expired": len(lapsed)}


#
# Grace beyond the interview's own hard timeout, which is
# `scheduled_minutes * 2.5` (see conversation.py's `_hard_timeout`) and differs
# per interview — a 45-minute interview legitimately runs far longer than a
# 15-minute one. The cutoff below is computed per row from its own
# `scheduled_minutes` for exactly that reason: a flat cutoff would fire before
# a longer interview's own self-cleanup has had its chance to run, misreporting
# a live interview as stalled.
STALLED_GRACE_SECONDS = 15 * 60
_HARD_TIMEOUT_MULTIPLIER = 2.5


@app.task(name="screening.maintenance.reconcile_stalled_interviews")
def reconcile_stalled_interviews() -> dict[str, int]:
    """Close out interviews whose live job died before it could finish.

    IN_PROGRESS is meant to be transient: the conducting job is the only thing
    that ever moves an interview out of it, by calling
    `persist_interview_record` when the candidate finishes, times out, or
    disconnects. If that job is killed first — a worker restart, a deploy, an
    OOM, LiveKit closing the room out from under it — nothing else ever runs
    that step, and the interview is stuck at IN_PROGRESS forever: no
    transcript, no report, and indistinguishable in the console from an
    interview genuinely happening right now. This is the seen case, not a
    hypothetical one — that is exactly how one candidate's interview was found
    stuck during development.
    #
    # There is no transcript to recover — the job died before the write that
    # would have produced one — so this can only mark the interview ABANDONED
    # with a reason a recruiter can read, never COMPLETED. A recruiter who
    # wants that candidate assessed re-sends the link.
    """
    # Local imports: these pull in the LiveKit SDK, which the rest of this
    # worker has no use for.
    from screening.domain.state_machine import EndReason
    from screening.realtime.session import InterviewRecord
    from screening.services.interviews.loader import persist_interview_record
    from screening.services.interviews.session_state import load_transcript_sync

    now = utc_now()
    with sync_session_scope() as db:
        # Started, never left IN_PROGRESS. Filtered against its own hard
        # timeout in Python below, not in SQL, because that cutoff depends on
        # each row's own `scheduled_minutes` — a candidate-set column no
        # meaningful WHERE clause can compare against `started_at` in one go.
        candidates = list(
            db.execute(
                select(Interview).where(
                    Interview.status == InterviewStatus.IN_PROGRESS.value,
                    Interview.started_at.is_not(None),
                )
            ).scalars()
        )
        stalled = [
            interview
            for interview in candidates
            # Redundant with the SQL filter above, but mypy has no way to know
            # that from a SQLAlchemy WHERE clause, and a real NULL here should
            # be skipped, not compared against, regardless.
            if interview.started_at is not None
            and interview.started_at
            < now
            - timedelta(
                seconds=interview.scheduled_minutes * 60 * _HARD_TIMEOUT_MULTIPLIER
                + STALLED_GRACE_SECONDS
            )
        ]
        recoverable: dict[str, InterviewRecord] = {}
        for interview in stalled:
            checkpoint = load_transcript_sync(interview.id)
            if checkpoint is not None and any(
                turn.speaker is Speaker.CANDIDATE for turn in checkpoint.turns
            ):
                recoverable[interview.id] = checkpoint
                continue
            interview.status = ensure_transition(interview.status, InterviewStatus.ABANDONED)
            # `preparation_error`, not `analysis_error`: the latter drives the
            # console's "Retry analysis" action, which needs a transcript this
            # interview never got — that button would 400. Re-preparation is
            # the only route back to READY an ABANDONED interview actually has
            # (see `_RETRYABLE`), so the message belongs on the field that
            # surfaces the retry button that works.
            interview.preparation_error = (
                "The interview session ended without completing — most likely a dropped "
                "connection or a worker restart while it was live — so no transcript was ever "
                "saved. Nothing to analyse. Re-preparing regenerates the blueprint (a small "
                "cost, since the failure was in the live call, not the prep) so a new link can "
                "be sent."
            )
            logger.warning(
                "interview_reconciled_as_stalled",
                interview_id=interview.id,
                started_at=interview.started_at.isoformat() if interview.started_at else None,
            )

    # Outside the session above: persisting is async and opens its own.
    for interview_id, checkpoint in recoverable.items():
        checkpoint.end_reason = EndReason.TECHNICAL_FAILURE
        asyncio.run(persist_interview_record(interview_id, checkpoint))
        logger.warning(
            "interview_recovered_from_checkpoint",
            interview_id=interview_id,
            turns=len(checkpoint.turns),
        )

    if stalled:
        logger.info("stalled_interviews_reconciled", count=len(stalled))
    return {"reconciled": len(stalled), "recovered": len(recoverable)}


@app.task(name="screening.maintenance.purge_candidates")
def purge_expired_candidates() -> dict[str, int]:
    """Delete candidate personal data past its retention date.

    A real deletion, not a flag: the résumé, the profile, the transcript, the
    recording keys and the report all go, because the interview rows cascade
    from the candidate. Retention that only marks a row is not retention.

    The report's aggregate competency rows are deleted too. Analytics across
    interviews is not a reason to keep a person's data past the period they
    were told about.
    """
    now = utc_now()
    with sync_session_scope() as db:
        due = list(
            db.execute(
                select(Candidate).where(
                    Candidate.purge_after.is_not(None), Candidate.purge_after < now
                )
            ).scalars()
        )
        for candidate in due:
            db.delete(candidate)

    if due:
        logger.info("candidates_purged", count=len(due))
    return {"purged": len(due)}


__all__ = [
    "analyse_interview_task",
    "deep_analyse_interview_task",
    "expire_lapsed_invites",
    "prepare_interview_task",
    "purge_expired_candidates",
    "reconcile_stalled_interviews",
]
