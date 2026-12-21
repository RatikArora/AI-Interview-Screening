"""Recruiter routes.

Every route here requires a Google Workspace session; the dependency is declared
once on the router rather than per handler, so a new endpoint is authenticated
by default and making one public is a visible, deliberate act.

Interviews are created from text, and files are turned into text by a separate
call. Two steps rather than one so the recruiter can see what we actually read
out of a PDF before a preparation run is spent on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, UploadFile
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from screening.api.dependencies import current_recruiter
from screening.core.config import settings
from screening.core.errors import InterviewStateError, NotFoundError, ValidationError
from screening.core.logging import get_logger
from screening.db.models import (
    AuditLog,
    Candidate,
    CompetencyResult,
    Interview,
    InterviewEventRow,
    LLMCall,
    Recruiter,
    Report,
    Role,
    TranscriptTurnRow,
)
from screening.db.session import get_session
from screening.schemas.common import StrictModel, utc_now
from screening.schemas.interview_brief import Difficulty
from screening.schemas.profile import CandidateProfile, Experience
from screening.schemas.transcript import EventType
from screening.services import audit
from screening.services.documents import MAX_FILE_BYTES, extract_text_with_repair
from screening.services.interviews.invite_email import compose as compose_invite
from screening.services.interviews.invite_email import expires_in_days as invite_expires_in_days
from screening.services.interviews.invites import candidate_url, expiry_from_now, mint_token
from screening.services.interviews.status import InterviewStatus, ensure_transition
from screening.services.issues import CONSOLE_KINDS, grouped_issues, record_issue
from screening.services.provider_health import provider_health
from screening.services.roles import SOURCE, fetch_postings, import_postings
from screening.services.storage import PLAYBACK_URL_TTL_SECONDS, list_recordings, playback_url
from screening.workers.tasks import (
    analyse_interview_task,
    deep_analyse_interview_task,
    prepare_interview_task,
)

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api/v1/recruiter",
    tags=["recruiter"],
    dependencies=[Depends(current_recruiter)],
)

# Short enough to be an extraction failure rather than a real document. Cheaper
# to reject here than to spend a preparation run discovering it.
MIN_DOCUMENT_CHARS = 200

# Read size for the upload cap below. Small enough that an oversized file is
# refused promptly, large enough not to make a legitimate 10 MB PDF a loop.
_UPLOAD_CHUNK_BYTES = 256 * 1024


class CreateInterviewRequest(StrictModel):
    candidate_name: str = Field(min_length=1, max_length=200)
    candidate_email: str = Field(max_length=320)
    resume_text: str = Field(min_length=MIN_DOCUMENT_CHARS)
    # Either pick a role from the registry, or paste one. `role_id` wins when
    # both arrive, and it is the path that avoids re-pasting and re-parsing the
    # same description for every candidate.
    role_id: str | None = None
    role_title: str = Field(default="", max_length=300)
    job_description: str = Field(default="")
    # Optional. Supplying it lets preparation attach code the candidate recently
    # wrote; omitting it changes nothing about the interview's depth.
    github_url: str | None = Field(default=None, max_length=500)
    scheduled_minutes: int = Field(
        default=settings.default_interview_minutes,
        ge=settings.min_interview_minutes,
        le=settings.max_interview_minutes,
    )
    recruiter_notes: str | None = None
    # Structured shaping. Both are optional and default to the plain interview;
    # they fold into the same brief the note does (schemas.interview_brief).
    difficulty: Difficulty = Difficulty.EASY
    focus_areas: list[str] = Field(default_factory=list, max_length=8)


class InterviewCreated(StrictModel):
    interview_id: str
    status: str


class SpendLine(StrictModel):
    purpose: str
    calls: int
    cost_usd: float


class InterviewSpend(StrictModel):
    total_usd: float = 0.0
    calls: int = 0
    by_purpose: list[SpendLine] = Field(default_factory=list)


async def _spend_for(db: AsyncSession, interview_id: str) -> InterviewSpend:
    rows = (
        await db.execute(
            select(
                LLMCall.purpose,
                func.count().label("calls"),
                func.coalesce(func.sum(LLMCall.cost_usd), 0.0).label("cost"),
            )
            .where(LLMCall.interview_id == interview_id)
            .group_by(LLMCall.purpose)
            .order_by(func.sum(LLMCall.cost_usd).desc())
        )
    ).all()
    lines = [
        SpendLine(purpose=purpose, calls=calls, cost_usd=round(float(cost), 5))
        for purpose, calls, cost in rows
    ]
    return InterviewSpend(
        total_usd=round(sum(line.cost_usd for line in lines), 5),
        calls=sum(line.calls for line in lines),
        by_purpose=lines,
    )


class InterviewDetail(StrictModel):
    interview_id: str
    status: str
    candidate_name: str
    role_title: str
    scheduled_minutes: int
    prepared_at: datetime | None = None
    preparation_error: str | None = None
    analysis_error: str | None = None
    sections: int = 0
    questions: int = 0
    # How much of the role this blueprint can actually settle. A plan that
    # covers three of seven competencies produces a report that says "not
    # assessed" four times, and the recruiter should know that before the link
    # goes out rather than after the candidate's time is spent.
    competencies_total: int = 0
    competencies_covered: int = 0
    competencies_uncovered: list[str] = Field(default_factory=list)
    # Invite state, never the link: the plaintext is unrecoverable by design,
    # and this endpoint is polled.
    invite_sent: bool = False
    invite_expires_at: datetime | None = None
    invite_consumed_at: datetime | None = None
    # What this one candidate cost us, itemised. Every model call is already
    # recorded for auditing; this is the same ledger totalled, because "what
    # does an interview cost" should not require a database client to answer.
    spend: InterviewSpend = Field(default_factory=lambda: InterviewSpend())
    attention: Attention = Field(default_factory=lambda: Attention())


async def _role_for(
    db: AsyncSession, request: CreateInterviewRequest, *, recruiter: Recruiter
) -> Role:
    """The role this interview is for: one from the registry, or a fresh one.

    A registry role is shared, so the second candidate for an opening reuses
    the competency structure the first one's preparation already paid for.
    """
    if request.role_id:
        role = (
            await db.execute(select(Role).where(Role.id == request.role_id))
        ).scalar_one_or_none()
        if role is None:
            raise NotFoundError(f"role {request.role_id} does not exist")
        return role

    if len(request.job_description.strip()) < MIN_DOCUMENT_CHARS:
        raise ValidationError(
            "Pick a role from the registry, or paste a job description of at "
            f"least {MIN_DOCUMENT_CHARS} characters."
        )
    if not request.role_title.strip():
        raise ValidationError("A pasted role needs a title.")

    # Not `in_registry`: an ad-hoc role belongs to this one interview and would
    # otherwise fill the picker with every one-off anyone ever typed.
    return Role(
        title=request.role_title,
        # Both are settled by the preparation pipeline, which reads the job
        # description properly. Guessing them here would only be overwritten.
        family="unclassified",
        seniority="unclassified",
        description_text=request.job_description,
        created_by_id=recruiter.id,
    )


class RoleSummary(StrictModel):
    id: str
    title: str
    department: str | None = None
    location: str | None = None
    source: str
    is_open: bool
    prepared: bool
    interviews: int


class CreateRoleRequest(StrictModel):
    title: str = Field(min_length=1, max_length=300)
    job_description: str = Field(min_length=MIN_DOCUMENT_CHARS)
    department: str | None = Field(default=None, max_length=120)


class ImportResult(StrictModel):
    added: int
    updated: int


@router.get("/roles", response_model=list[RoleSummary])
async def list_roles(
    include_closed: bool = False,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> list[RoleSummary]:
    """The registry. Ad-hoc roles created by a single interview are excluded."""
    counts = (
        select(Interview.role_id, func.count().label("n")).group_by(Interview.role_id).subquery()
    )
    query = (
        select(Role, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.role_id == Role.id)
        .where(Role.in_registry.is_(True))
        .order_by(Role.is_open.desc(), Role.title)
    )
    if not include_closed:
        query = query.where(Role.is_open.is_(True))

    return [
        RoleSummary(
            id=role.id,
            title=role.title,
            department=role.department,
            location=role.location,
            source=role.source,
            is_open=role.is_open,
            prepared=role.role_spec is not None,
            interviews=int(n),
        )
        for role, n in (await db.execute(query)).all()
    ]


@router.post("/roles", response_model=RoleSummary, status_code=201)
async def create_role(
    request: CreateRoleRequest,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> RoleSummary:
    role = Role(
        title=request.title,
        family="unclassified",
        seniority="unclassified",
        description_text=request.job_description,
        department=request.department,
        created_by_id=recruiter.id,
        source="manual",
        in_registry=True,
    )
    db.add(role)
    await db.flush()
    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.ROLE_ADDED,
        entity_type="role",
        entity_id=role.id,
        title=role.title,
        source="manual",
    )
    await db.commit()
    return RoleSummary(
        id=role.id,
        title=role.title,
        department=role.department,
        location=role.location,
        source=role.source,
        is_open=role.is_open,
        prepared=False,
        interviews=0,
    )


@router.post("/roles/import", response_model=ImportResult)
async def import_roles(
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> ImportResult:
    """Pull the currently open postings from the applicant tracking system."""
    postings = await fetch_postings()
    added, updated = await import_postings(db, recruiter=recruiter, postings=postings)
    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.ROLES_IMPORTED,
        entity_type="role",
        entity_id=SOURCE,
        added=added,
        updated=updated,
    )
    await db.commit()
    return ImportResult(added=added, updated=updated)


@router.post("/interviews", response_model=InterviewCreated, status_code=201)
async def create_interview(
    request: CreateInterviewRequest,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> InterviewCreated:
    """Create an interview and queue its preparation.

    The row is committed before the task is queued. Queueing first would let a
    worker pick up an interview id that does not exist yet.
    """
    role = await _role_for(db, request, recruiter=recruiter)
    candidate = Candidate(
        full_name=request.candidate_name,
        email=request.candidate_email,
        resume_text=request.resume_text,
        github_url=request.github_url,
        # Set at creation rather than at deletion time: a retention period that
        # is only decided when someone gets round to deleting is not a policy.
        purge_after=utc_now() + timedelta(days=settings.candidate_retention_days),
    )
    db.add_all([role, candidate])
    await db.flush()

    interview = Interview(
        candidate_id=candidate.id,
        role_id=role.id,
        created_by_id=recruiter.id,
        status=InterviewStatus.DRAFT.value,
        scheduled_minutes=request.scheduled_minutes,
        recruiter_notes=request.recruiter_notes,
        difficulty=request.difficulty.value,
        # Trimmed and de-blanked here so the stored list is the one the brief
        # renders from; an all-blank list becomes NULL rather than "[]".
        focus_areas=[a.strip() for a in request.focus_areas if a.strip()] or None,
    )
    db.add(interview)
    await db.flush()
    interview_id = interview.id
    minutes = interview.scheduled_minutes
    await db.commit()

    # A broker that refuses the job would otherwise leave a DRAFT row nobody
    # will ever pick up and nobody can tell apart from one about to start.
    try:
        prepare_interview_task.delay(interview_id)
    except Exception as exc:
        logger.error("preparation_enqueue_failed", interview_id=interview_id, error=str(exc))
        interview.status = ensure_transition(interview.status, InterviewStatus.FAILED)
        interview.preparation_error = f"could not queue preparation: {exc}"[:2000]
        await db.commit()
        return InterviewCreated(interview_id=interview_id, status=interview.status)

    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.INTERVIEW_CREATED,
        entity_type="interview",
        entity_id=interview_id,
        candidate_email=request.candidate_email,
        role_title=request.role_title,
    )
    await db.commit()

    logger.info("interview_created", interview_id=interview_id, minutes=minutes)
    return InterviewCreated(interview_id=interview_id, status=InterviewStatus.DRAFT.value)


# Statuses a recruiter may re-queue from: never one that already has, or is
# about to have, a blueprint being written.
#
# ABANDONED belongs here even though its blueprint is already fine — the state
# machine has always permitted ABANDONED -> PREPARING (see
# services.interviews.status), but this set never caught up to it, so the only
# recovery path a stuck-and-reconciled interview actually has was unreachable
# from the API. Re-preparing costs a little to regenerate a blueprint that
# didn't need fixing, but it is the one route back to READY that exists, and a
# 400 in its place is worse than the small spend.
_RETRYABLE = frozenset(
    {
        InterviewStatus.DRAFT,
        InterviewStatus.FAILED,
        InterviewStatus.EXPIRED,
        InterviewStatus.ABANDONED,
    }
)


@router.post("/interviews/{interview_id}/prepare", response_model=InterviewCreated)
async def retry_preparation(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
) -> InterviewCreated:
    """Re-queue preparation after a failure.

    Preparation is never retried automatically — a failed run is nearly always
    a bad résumé parse or an exhausted budget, and an automatic retry would
    fail identically while billing a second time. This is the deliberate retry.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.id == interview_id))
    ).scalar_one_or_none()
    if interview is None:
        raise NotFoundError(f"interview {interview_id} does not exist")

    if InterviewStatus(interview.status) not in _RETRYABLE:
        raise InterviewStateError(
            f"an interview that is {interview.status} cannot be re-prepared",
            context={"status": interview.status},
        )

    interview.preparation_error = None
    await db.commit()

    prepare_interview_task.delay(interview_id)
    logger.info("preparation_requeued", interview_id=interview_id)
    return InterviewCreated(interview_id=interview_id, status=interview.status)


@router.post("/interviews/{interview_id}/analyse", response_model=InterviewCreated)
async def retry_analysis(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
) -> InterviewCreated:
    """Re-queue the report after a failed analysis run.

    Same reasoning as preparation: never automatic, because the usual causes —
    an interview nobody spoke in, a spend ceiling — repeat identically and bill
    again. The recruiter decides, having read what actually went wrong.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.id == interview_id))
    ).scalar_one_or_none()
    if interview is None:
        raise NotFoundError(f"interview {interview_id} does not exist")

    status = InterviewStatus(interview.status)
    if status not in (InterviewStatus.COMPLETED, InterviewStatus.ANALYSED):
        raise InterviewStateError(
            f"an interview that is {interview.status} has nothing to analyse",
            context={"status": interview.status},
        )

    interview.analysis_error = None
    interview.analysis_failed_at = None
    await db.commit()

    analyse_interview_task.delay(interview_id)
    logger.info("analysis_requeued", interview_id=interview_id)
    return InterviewCreated(interview_id=interview_id, status=interview.status)


def _coverage(role_spec: dict[str, Any] | None, sections: list[Any]) -> dict[str, Any]:
    """Which of the role's competencies any question in the blueprint targets."""
    if not role_spec:
        return {}
    competencies = {c["id"]: c["name"] for c in role_spec.get("competencies", [])}
    targeted = {
        cid
        for section in sections
        for question in section["questions"]
        for cid in question.get("competency_ids", [])
    }
    return {
        "competencies_total": len(competencies),
        "competencies_covered": len(targeted & competencies.keys()),
        "competencies_uncovered": sorted(
            name for cid, name in competencies.items() if cid not in targeted
        ),
    }


class Attention(StrictModel):
    """What the browser observed, stated and not interpreted.

    None of this is a verdict. Someone who left the tab four times may have been
    fighting a notification storm, and someone who thought for forty seconds
    before answering may simply have been thinking. It is here so a recruiter
    reading the transcript can see it, and weigh it themselves.
    """

    focus_lost_count: int = 0
    focus_lost_seconds: int = 0
    longest_pause_seconds: int = 0
    longest_pause_question_id: str | None = None


def fold_attention(
    events: Sequence[tuple[str, int, str | None]], duration_seconds: int | None
) -> Attention:
    """Reduce (type, at_ms, question_id) triples, in time order, to the summary.

    Separated from the query so it can be tested against the sequences a browser
    actually produces: focus events arrive from an untrusted page in any order
    and any multiplicity, and a return with no matching loss, or a loss with no
    matching return, both have to fold to something sane.
    """
    away_since: int | None = None
    lost_count = 0
    lost_ms = 0
    asked_at: dict[str, int] = {}
    longest: tuple[int, str | None] = (0, None)

    for kind, at_ms, question_id in events:
        if kind == EventType.FOCUS_LOST.value:
            # Only the first of a repeated run counts, so a browser that fires
            # both `visibilitychange` and `blur` does not double the time away.
            if away_since is None:
                away_since = at_ms
                lost_count += 1
        elif kind == EventType.FOCUS_RETURNED.value:
            if away_since is not None:
                lost_ms += at_ms - away_since
                away_since = None
        elif kind == EventType.QUESTION_ASKED.value and question_id:
            asked_at[question_id] = at_ms
        elif kind == EventType.ANSWER_STARTED.value and question_id:
            started = asked_at.get(question_id)
            if started is not None and at_ms - started > longest[0]:
                longest = (at_ms - started, question_id)

    # Someone who leaves and never comes back sends no matching return, so the
    # final gap runs to the end of the interview. Measuring it to the last event
    # instead scored that case as zero seconds away — and when the FOCUS_LOST is
    # itself the last event, which is exactly what "walked off and never came
    # back" looks like, it subtracted the timestamp from itself.
    if away_since is not None:
        ended_at_ms = max((duration_seconds or 0) * 1000, events[-1][1] if events else 0)
        lost_ms += max(ended_at_ms - away_since, 0)

    return Attention(
        focus_lost_count=lost_count,
        focus_lost_seconds=lost_ms // 1000,
        longest_pause_seconds=longest[0] // 1000,
        longest_pause_question_id=longest[1],
    )


async def _attention_for(
    db: AsyncSession, interview_id: str, *, duration_seconds: int | None
) -> Attention:
    rows = (
        await db.execute(
            select(
                InterviewEventRow.type,
                InterviewEventRow.at_ms,
                InterviewEventRow.question_id,
            )
            .where(InterviewEventRow.interview_id == interview_id)
            .order_by(InterviewEventRow.at_ms)
        )
    ).all()
    return fold_attention([(r[0], r[1], r[2]) for r in rows], duration_seconds)


@router.get("/interviews/{interview_id}", response_model=InterviewDetail)
async def get_interview(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
) -> InterviewDetail:
    """Status, and enough of the blueprint to see that preparation did something."""
    row = (
        await db.execute(
            select(Interview, Candidate, Role)
            .join(Candidate, Interview.candidate_id == Candidate.id)
            .join(Role, Interview.role_id == Role.id)
            .where(Interview.id == interview_id)
        )
    ).first()
    if row is None:
        raise NotFoundError(f"interview {interview_id} does not exist")
    interview, candidate, role = row

    sections = interview.blueprint["sections"] if interview.blueprint else []

    return InterviewDetail(
        interview_id=interview.id,
        status=interview.status,
        candidate_name=candidate.full_name,
        role_title=role.title,
        scheduled_minutes=interview.scheduled_minutes,
        prepared_at=interview.prepared_at,
        preparation_error=interview.preparation_error,
        analysis_error=interview.analysis_error,
        sections=len(sections),
        questions=sum(len(section["questions"]) for section in sections),
        **_coverage(role.role_spec, sections),
        invite_sent=interview.invite_token_hash is not None,
        invite_expires_at=interview.invite_expires_at,
        invite_consumed_at=interview.invite_consumed_at,
        spend=await _spend_for(db, interview.id),
        attention=await _attention_for(
            db, interview.id, duration_seconds=interview.duration_seconds
        ),
    )


class InterviewListItem(StrictModel):
    interview_id: str
    candidate_name: str
    candidate_email: str
    # "Razorpay · 6 yrs · Go, Postgres" — enough to place a candidate without
    # opening the interview.
    meta: str
    stage: str
    role_title: str
    created_at: datetime
    role_id: str
    invite_sent: bool
    # Whatever went wrong in the last automated step, verbatim. The console
    # showed "Preparation failed" and "Analysing" with no way to learn more.
    error: str | None = None
    # Triage, not judgement. See InterviewCoverage: how complete and how
    # substantiated this interview is, never how good the candidate was.
    coverage: InterviewCoverage | None = None


class InterviewCoverage(StrictModel):
    """How much of the interview actually produced evidence.

    Deliberately not a score and deliberately not comparable across roles as a
    measure of candidate quality — see schemas.report, which forbids ranking.
    What this answers is "whose transcript is worth reading first": an interview
    that never got to half its competencies is not a weak candidate, it is an
    incomplete interview, and those two must never look the same in a list.
    """

    competencies: int
    assessed: int
    strong: int
    # assessed / competencies. None when nothing was planned, which cannot
    # happen for a real blueprint but must not divide by zero.
    completeness: float | None = None
    # strong / assessed — of what was examined, how much landed firmly.
    substantiation: float | None = None


def _coverage_from(competencies: int, assessed: int, strong: int) -> InterviewCoverage | None:
    """Build the coverage figures, or nothing when there is no report to read.

    ``substantiation`` stays None rather than becoming 0.0 when nothing was
    assessed: an interview that examined no competency has not demonstrated an
    absence of strong evidence, and a zero there would read as one.
    """
    if competencies <= 0:
        return None
    return InterviewCoverage(
        competencies=competencies,
        assessed=assessed,
        strong=strong,
        completeness=round(assessed / competencies, 3),
        substantiation=round(strong / assessed, 3) if assessed else None,
    )


class InterviewPage(StrictModel):
    """One page of the console list, and how many there are in total.

    The count is not ``len(items)``: the console headline says how many
    candidates exist for the filter, and a recruiter who sees "50 candidates"
    because that is the page size has been told something false.
    """

    items: list[InterviewListItem]
    total: int


# Every InterviewStatus member is listed on purpose: a status added later
# without an entry here fails this lookup instead of rendering a blank stage
# in the console.
_STAGE_LABELS: dict[InterviewStatus, str] = {
    InterviewStatus.DRAFT: "Parsing résumé",
    InterviewStatus.PREPARING: "Parsing résumé",
    InterviewStatus.READY: "Blueprint ready",
    InterviewStatus.IN_PROGRESS: "Interviewing",
    # "Interviewed" read as a resting state, and it never is one: analysis is
    # queued the moment the transcript commits (see interviews/loader.py), so
    # every interview passing through COMPLETED has a job in flight. A recruiter
    # watching this column had no way to tell work-in-progress from work that
    # never started. The failed case is a different label entirely, which is
    # exactly what `analysis_error` was added to make possible.
    InterviewStatus.COMPLETED: "Analysing",
    InterviewStatus.ANALYSED: "Report ready",
    InterviewStatus.FAILED: "Preparation failed",
    InterviewStatus.EXPIRED: "Link expired",
    InterviewStatus.ABANDONED: "Not completed",
}


def _stage_label(status: InterviewStatus, *, analysis_failed: bool = False) -> str:
    """The stage as a recruiter should read it.

    Status alone cannot say this: a run whose analysis failed stays at COMPLETED
    forever, and calling that "Analysing" promises a report that is never coming.
    """
    if analysis_failed and status is InterviewStatus.COMPLETED:
        return "Analysis failed"
    return _STAGE_LABELS[status]


def _most_recent_experience(experiences: list[Experience]) -> Experience | None:
    """The employer worth naming in a one-line summary.

    Résumés list experience reverse-chronologically, but a current role (no
    end date) can sit anywhere in that list and outranks whatever is listed
    first.
    """
    for experience in experiences:
        if experience.end is None:
            return experience
    return experiences[0] if experiences else None


def _profile_meta_line(profile: CandidateProfile | None) -> str:
    """The one-line summary: "Razorpay · 6 yrs · Go, Postgres".

    ``None`` means preparation has not parsed a résumé yet, which is itself
    worth telling the recruiter rather than leaving the cell blank.
    """
    if profile is None:
        return "Résumé not parsed yet"

    parts: list[str] = []
    recent = _most_recent_experience(profile.experiences)
    if recent is not None:
        parts.append(recent.organisation)
    parts.append(f"{round(profile.total_experience_years)} yrs")
    skills = ", ".join(skill.name for skill in profile.skills[:3])
    if skills:
        parts.append(skills)
    return " · ".join(parts)


@router.get("/interviews", response_model=InterviewPage)
async def list_interviews(
    db: AsyncSession = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status: InterviewStatus | None = Query(default=None),
    role_id: str | None = Query(default=None),
    search: str | None = Query(default=None, max_length=120),
    sort: Literal["recent", "coverage"] = Query(default="recent"),
) -> InterviewPage:
    """The console's candidate list.

    One query with every join rather than N+1: this is the screen a recruiter
    leaves open all day, and every extra round trip would be paid once per row.
    Coverage comes from the flattened competency_results table, which exists for
    exactly this kind of cross-interview question, so no report JSONB is parsed
    to render a list.
    """
    # Ordered-set aggregates are not needed here; plain conditional counts are,
    # and they collapse to one row per interview so the outer join stays 1:1.
    coverage_sq = (
        select(
            CompetencyResult.interview_id.label("interview_id"),
            func.count().label("competencies"),
            func.count().filter(CompetencyResult.level != "not_assessed").label("assessed"),
            func.count().filter(CompetencyResult.level == "strong_evidence").label("strong"),
        )
        .group_by(CompetencyResult.interview_id)
        .subquery()
    )

    query = (
        select(Interview, Candidate, Role, coverage_sq)
        .join(Candidate, Interview.candidate_id == Candidate.id)
        .join(Role, Interview.role_id == Role.id)
        .outerjoin(coverage_sq, coverage_sq.c.interview_id == Interview.id)
        .offset(offset)
        .limit(limit)
    )
    total_query = select(func.count()).select_from(Interview)

    filters = []
    if status is not None:
        filters.append(Interview.status == status.value)
    if role_id is not None:
        filters.append(Interview.role_id == role_id)
    if search:
        # Candidate name or email. ilike rather than a tsvector: the list is
        # thousands of rows at most and a search index would be the larger
        # thing to keep correct.
        pattern = f"%{search.strip()}%"
        filters.append(Candidate.full_name.ilike(pattern) | Candidate.email.ilike(pattern))
    for condition in filters:
        query = query.where(condition)
        total_query = total_query.where(condition)
    if search:
        total_query = total_query.join(Candidate, Interview.candidate_id == Candidate.id)

    if sort == "coverage":
        # Completeness first, then how much of it landed firmly. NULLS LAST so
        # interviews with no report yet sink rather than masquerading as zero.
        completeness = coverage_sq.c.assessed * 1.0 / func.nullif(coverage_sq.c.competencies, 0)
        query = query.order_by(
            completeness.desc().nullslast(),
            coverage_sq.c.strong.desc().nullslast(),
            Interview.created_at.desc(),
        )
    else:
        query = query.order_by(Interview.created_at.desc())

    rows = (await db.execute(query)).all()
    total = (await db.execute(total_query)).scalar_one()

    items: list[InterviewListItem] = []
    for interview, candidate, role, _cov_id, competencies, assessed, strong in rows:
        profile = (
            CandidateProfile.model_validate(candidate.profile)
            if candidate.profile is not None
            else None
        )
        coverage = _coverage_from(int(competencies or 0), int(assessed or 0), int(strong or 0))
        items.append(
            InterviewListItem(
                interview_id=interview.id,
                candidate_name=candidate.full_name,
                candidate_email=candidate.email,
                meta=_profile_meta_line(profile),
                stage=_stage_label(
                    InterviewStatus(interview.status),
                    analysis_failed=interview.analysis_error is not None,
                ),
                role_title=role.title,
                role_id=role.id,
                created_at=interview.created_at,
                invite_sent=interview.invite_token_hash is not None,
                error=interview.preparation_error or interview.analysis_error,
                coverage=coverage,
            )
        )
    return InterviewPage(items=items, total=total)


class InterviewInputs(StrictModel):
    role_title: str
    job_description: str
    resume_text: str | None = None
    github_url: str | None = None
    recruiter_notes: str | None = None


@router.get("/interviews/{interview_id}/inputs", response_model=InterviewInputs)
async def get_interview_inputs(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> InterviewInputs:
    """What the recruiter gave us, so the console can show it back to them.

    Audited like the report and the recordings: résumé text and job
    descriptions are the same class of sensitive candidate data, just read
    earlier in the interview's life.
    """
    row = (
        await db.execute(
            select(Interview, Candidate, Role)
            .join(Candidate, Interview.candidate_id == Candidate.id)
            .join(Role, Interview.role_id == Role.id)
            .where(Interview.id == interview_id)
        )
    ).first()
    if row is None:
        raise NotFoundError(f"interview {interview_id} does not exist")
    interview, candidate, role = row

    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.CANDIDATE_INPUTS_VIEWED,
        entity_type="interview",
        entity_id=interview_id,
    )
    await db.commit()

    return InterviewInputs(
        role_title=role.title,
        job_description=role.description_text,
        resume_text=candidate.resume_text,
        github_url=candidate.github_url,
        recruiter_notes=interview.recruiter_notes,
    )


class ExtractedDocument(StrictModel):
    filename: str
    characters: int
    text: str


@router.post("/documents/extract", response_model=ExtractedDocument)
async def extract_document(file: UploadFile) -> ExtractedDocument:
    """Read a résumé or job description file and hand back its text.

    Separate from interview creation on purpose: the recruiter sees what we
    actually read before a preparation run is spent on it. A résumé that
    extracts badly otherwise produces an interview built on nothing, and that
    goes unnoticed until a candidate is already on the call.
    """
    name = file.filename or "upload"
    text = await extract_text_with_repair(name, await _read_capped(file))
    return ExtractedDocument(filename=name, characters=len(text), text=text)


async def _read_capped(file: UploadFile) -> bytes:
    """Read an upload, refusing one that is over the limit part-way through.

    ``await file.read()`` buffers the whole body first and only then lets
    documents.py measure it, so the size guard could only fire once the bytes
    were already resident — a 2 GB upload took the container out before the
    limit it violated was ever consulted. Reading in chunks means the refusal
    costs one chunk over the cap instead of the whole file.
    """
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_CHUNK_BYTES):
        total += len(chunk)
        if total > MAX_FILE_BYTES:
            raise ValidationError(
                f"that file is larger than the {MAX_FILE_BYTES // 1_000_000} MB limit"
            )
        chunks.append(chunk)
    return b"".join(chunks)


class InviteMinted(StrictModel):
    """Shown once. The link cannot be recovered afterwards, only replaced.

    Carries the whole message, not just the link. This system sends no email —
    the recruiter sends it from their own account — so composing it here is
    what stops every invitation being improvised, and stops one of them
    promising a 25-minute interview that was configured for 40.
    """

    interview_id: str
    invite_url: str
    expires_at: datetime
    email_subject: str
    email_body: str


@router.post("/interviews/{interview_id}/invite", response_model=InviteMinted)
async def mint_invite(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> InviteMinted:
    """Mint a candidate link, invalidating any previous one.

    Returned exactly once: only the hash is stored, so this response is the
    single moment the plaintext exists on our side. Re-minting is how a lost
    link is replaced, and it revokes the old one by overwriting its hash.
    """
    row = (
        await db.execute(
            select(Interview, Candidate, Role)
            .join(Candidate, Interview.candidate_id == Candidate.id)
            .join(Role, Interview.role_id == Role.id)
            .where(Interview.id == interview_id)
        )
    ).first()
    if row is None:
        raise NotFoundError(f"interview {interview_id} does not exist")
    interview, candidate, role = row

    if InterviewStatus(interview.status) is not InterviewStatus.READY:
        raise InterviewStateError(
            "an interview can only be sent to a candidate once it is ready",
            context={"status": interview.status},
        )

    token, token_hash = mint_token()
    interview.invite_token_hash = token_hash
    interview.invite_expires_at = expiry_from_now()
    interview.invite_consumed_at = None
    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.INVITE_MINTED,
        entity_type="interview",
        entity_id=interview_id,
    )
    await db.commit()

    logger.info("invite_minted", interview_id=interview_id)
    url = candidate_url(token)
    message = compose_invite(
        candidate_name=candidate.full_name,
        role_title=role.title,
        scheduled_minutes=interview.scheduled_minutes,
        invite_url=url,
        recruiter_name=recruiter.full_name,
        expires_in_days=invite_expires_in_days(),
    )
    return InviteMinted(
        interview_id=interview_id,
        invite_url=url,
        expires_at=interview.invite_expires_at,
        email_subject=message.subject,
        email_body=message.body,
    )


class TranscriptTurnOut(StrictModel):
    id: str
    speaker: str
    kind: str
    text: str
    start_ms: int


class TranscriptOut(StrictModel):
    interview_id: str
    duration_seconds: int
    turns: list[TranscriptTurnOut]


@router.get("/interviews/{interview_id}/transcript", response_model=TranscriptOut)
async def get_transcript(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
) -> TranscriptOut:
    """What was actually said, in order.

    Available as soon as the interview ends, without waiting for a report. When
    analysis fails — or when the candidate said almost nothing and there is
    nothing to analyse — this is the only record of what happened, and a
    recruiter should not have to take our word for it.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.id == interview_id))
    ).scalar_one_or_none()
    if interview is None:
        raise NotFoundError(f"interview {interview_id} does not exist")

    rows = (
        await db.execute(
            select(TranscriptTurnRow)
            .where(TranscriptTurnRow.interview_id == interview_id)
            .order_by(TranscriptTurnRow.start_ms)
        )
    ).scalars()

    return TranscriptOut(
        interview_id=interview_id,
        duration_seconds=interview.duration_seconds or 0,
        turns=[
            TranscriptTurnOut(
                id=row.id,
                speaker=row.speaker,
                kind=row.kind,
                text=row.text,
                start_ms=row.start_ms,
            )
            for row in rows
        ],
    )


class RecordingSegment(StrictModel):
    key: str
    url: str


class Recordings(StrictModel):
    """Segments in order. A resumed interview has more than one."""

    interview_id: str
    expires_in_seconds: int
    segments: list[RecordingSegment]


@router.get("/interviews/{interview_id}/recordings", response_model=Recordings)
async def get_recordings(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> Recordings:
    """Short-lived playback links for the interview media.

    Minted per request and audited, because this is the most sensitive thing
    the system holds: a recording of a real person answering questions about
    their career. A permanent URL that works once forwarded is not acceptable
    for that, so these expire in minutes.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.id == interview_id))
    ).scalar_one_or_none()
    if interview is None:
        raise NotFoundError(f"interview {interview_id} does not exist")

    keys = list_recordings(interview_id)
    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.RECORDING_ACCESSED,
        entity_type="interview",
        entity_id=interview_id,
        segments=len(keys),
    )
    await db.commit()

    return Recordings(
        interview_id=interview_id,
        expires_in_seconds=PLAYBACK_URL_TTL_SECONDS,
        segments=[RecordingSegment(key=key, url=playback_url(key)) for key in keys],
    )


@router.get("/interviews/{interview_id}/report")
async def get_report(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> dict[str, Any]:
    """The recruiter report, returned as stored.

    Served as the raw validated payload rather than re-serialised through a
    response model: it was validated on the way in, it is versioned, and
    re-declaring the whole contract here would only create a second definition
    to keep in step with the first.
    """
    # Scoped to the standard report: an interview can now carry a deep report
    # too, and an unscoped scalar_one_or_none() would raise on two rows. The
    # deep report is served through /reports (below).
    report = (
        await db.execute(
            select(Report).where(Report.interview_id == interview_id, Report.kind == "standard")
        )
    ).scalar_one_or_none()
    if report is None:
        raise NotFoundError(f"interview {interview_id} has no report yet")

    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.REPORT_VIEWED,
        entity_type="interview",
        entity_id=interview_id,
    )
    await db.commit()

    return _report_payload(report)


def _report_payload(report: Report) -> dict[str, Any]:
    """The stored report payload with its row-level metadata folded in."""
    payload: dict[str, Any] = dict(report.payload)
    payload["kind"] = report.kind
    payload["cost_usd"] = report.cost_usd
    payload["generated_at"] = report.created_at.isoformat()
    return payload


@router.get("/interviews/{interview_id}/reports")
async def list_reports(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> list[dict[str, Any]]:
    """Every report for an interview — the standard pass, and the deep one if run.

    The console paginates between them. Ordered standard-first so the page a
    recruiter lands on is the one that always exists.
    """
    reports = list(
        (await db.execute(select(Report).where(Report.interview_id == interview_id))).scalars()
    )
    if reports:
        await audit.record(
            db,
            actor=recruiter,
            action=audit.Action.REPORT_VIEWED,
            entity_type="interview",
            entity_id=interview_id,
        )
        await db.commit()

    ordered = sorted(reports, key=lambda r: 0 if r.kind == "standard" else 1)
    return [_report_payload(report) for report in ordered]


@router.post("/interviews/{interview_id}/analyse/deep", response_model=InterviewCreated)
async def deep_analyse(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> InterviewCreated:
    """Queue a deep re-analysis: every reader on the reasoning model, each finding
    adversarially re-checked, and a coverage-driven next-round plan.

    Only meaningful once the standard report exists, so it is gated on ANALYSED.
    It never disturbs the standard report — it writes a second, deep one.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.id == interview_id))
    ).scalar_one_or_none()
    if interview is None:
        raise NotFoundError(f"interview {interview_id} does not exist")

    if InterviewStatus(interview.status) is not InterviewStatus.ANALYSED:
        raise InterviewStateError(
            f"a deep re-analysis needs a completed standard report first; this interview "
            f"is {interview.status}",
            context={"status": interview.status},
        )

    deep_analyse_interview_task.delay(interview_id)
    logger.info("deep_analysis_requested", interview_id=interview_id)
    return InterviewCreated(interview_id=interview_id, status=interview.status)


class RecordingCopyRequest(StrictModel):
    interview_id: str
    requested_at: datetime
    candidate_name: str
    candidate_email: str


@router.get("/copy-requests", response_model=list[RecordingCopyRequest])
async def list_copy_requests(
    db: AsyncSession = Depends(get_session),
) -> list[RecordingCopyRequest]:
    """Candidates still waiting for a copy of their own recording, newest first.

    Read-only over another module's audit entries: the request is logged
    wherever the candidate makes it (see candidate.request_recording_copy);
    this only surfaces it for someone to act on.

    A request drops off this list once it has been marked sent. Without that
    the list only ever grows, and a queue that cannot be cleared is one nobody
    works — which turns a data-subject request into a promise we quietly break.
    """
    fulfilled = select(AuditLog.entity_id).where(
        AuditLog.action == audit.Action.RECORDING_COPY_SENT.value,
        AuditLog.entity_type == "interview",
    )
    rows = (
        await db.execute(
            select(AuditLog.entity_id, AuditLog.created_at, Candidate.full_name, Candidate.email)
            .join(Interview, Interview.id == AuditLog.entity_id)
            .join(Candidate, Candidate.id == Interview.candidate_id)
            .where(
                AuditLog.action == audit.Action.RECORDING_COPY_REQUESTED.value,
                AuditLog.entity_type == "interview",
                AuditLog.entity_id.not_in(fulfilled),
            )
            .order_by(AuditLog.created_at.desc())
        )
    ).all()
    return [
        RecordingCopyRequest(
            interview_id=interview_id,
            requested_at=requested_at,
            candidate_name=candidate_name,
            candidate_email=candidate_email,
        )
        for interview_id, requested_at, candidate_name, candidate_email in rows
    ]


@router.post("/copy-requests/{interview_id}/sent", status_code=204)
async def mark_copy_request_sent(
    interview_id: str,
    db: AsyncSession = Depends(get_session),
    recruiter: Recruiter = Depends(current_recruiter),
) -> None:
    """Record that this recruiter sent the candidate their recording.

    Nothing is sent from here — this system has no outbound mail. The recruiter
    sends the file from their own account and says so here, which is what takes
    the request off the queue and puts their name against it.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.id == interview_id))
    ).scalar_one_or_none()
    if interview is None:
        raise NotFoundError(f"interview {interview_id} does not exist")

    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.RECORDING_COPY_SENT,
        entity_type="interview",
        entity_id=interview_id,
    )
    await db.commit()


# --- operations -------------------------------------------------------------
#
# Everything below reads from tables that were already being written: the
# interview lifecycle columns and the llm_calls ledger. No new instrumentation,
# which is why this is aggregation rather than a logging pipeline.


class PipelineStage(StrictModel):
    status: str
    label: str
    count: int


class OpsFailure(StrictModel):
    interview_id: str
    candidate_name: str
    role_title: str
    # "preparation" | "analysis" | "abandoned" — which phase gave up.
    kind: str
    error: str
    at: datetime


class ModelStat(StrictModel):
    model: str
    purpose: str
    prompt_version: str
    calls: int
    errors: int
    p50_ms: int
    p95_ms: int
    avg_attempts: float
    cost_usd: float


class CostSlice(StrictModel):
    key: str
    cost_usd: float
    calls: int


class LLMError(StrictModel):
    purpose: str
    model: str
    prompt_version: str
    attempts: int
    error: str
    at: datetime


class AgentCrash(StrictModel):
    interview_id: str
    candidate_name: str
    phase: str
    error_type: str
    error: str
    at: datetime


class OpsOverview(StrictModel):
    since: datetime
    days: int
    pipeline: list[PipelineStage]
    failures: list[OpsFailure]
    crashes: list[AgentCrash]
    models: list[ModelStat]
    cost_by_purpose: list[CostSlice]
    total_cost_usd: float
    llm_calls: int
    llm_errors: int


@router.get("/ops", response_model=OpsOverview)
async def ops_overview(
    db: AsyncSession = Depends(get_session),
    days: int = Query(default=7, ge=1, le=90),
) -> OpsOverview:
    """Failures, model behaviour and pipeline state on one screen.

    The window applies to the ledger and to the failure list, not to the
    pipeline counts: an interview stuck in ``preparing`` for a fortnight is
    exactly the thing this screen exists to surface, so it is counted whenever
    it was created.
    """
    since = utc_now() - timedelta(days=days)

    stage_rows = (
        await db.execute(select(Interview.status, func.count()).group_by(Interview.status))
    ).all()
    counts = {str(status): int(count) for status, count in stage_rows}
    pipeline = [
        PipelineStage(
            status=member.value,
            # The candidate list shows draft and preparing as one stage; an
            # operator needs them apart, or the pipeline shows the same label twice.
            label=(
                "Queued"
                if member is InterviewStatus.DRAFT
                else _STAGE_LABELS.get(member, member.value)
            ),
            count=counts.get(member.value, 0),
        )
        for member in InterviewStatus
    ]

    failure_rows = (
        await db.execute(
            select(Interview, Candidate, Role)
            .join(Candidate, Interview.candidate_id == Candidate.id)
            .join(Role, Interview.role_id == Role.id)
            .where(
                Interview.created_at >= since,
                (Interview.preparation_error.is_not(None))
                | (Interview.analysis_error.is_not(None))
                | (Interview.status == InterviewStatus.ABANDONED.value),
            )
            .order_by(Interview.created_at.desc())
            .limit(50)
        )
    ).all()
    failures: list[OpsFailure] = []
    for interview, candidate, role in failure_rows:
        if interview.status == InterviewStatus.ABANDONED.value:
            kind = "abandoned"
        elif interview.analysis_error is not None:
            kind = "analysis"
        else:
            kind = "preparation"
        failures.append(
            OpsFailure(
                interview_id=interview.id,
                candidate_name=candidate.full_name,
                role_title=role.title,
                kind=kind,
                error=interview.preparation_error
                or interview.analysis_error
                or "The session ended before a transcript was saved.",
                at=interview.analysis_failed_at or interview.created_at,
            )
        )

    # Agent crashes: the live job dying is invisible everywhere else, since its
    # stack trace goes to the worker's stderr and nowhere durable.
    crash_rows = (
        await db.execute(
            select(InterviewEventRow, Candidate)
            .join(Interview, InterviewEventRow.interview_id == Interview.id)
            .join(Candidate, Interview.candidate_id == Candidate.id)
            .where(
                InterviewEventRow.type == EventType.AGENT_ERROR.value,
                InterviewEventRow.recorded_at >= since,
            )
            .order_by(InterviewEventRow.recorded_at.desc())
            .limit(40)
        )
    ).all()
    crashes = [
        AgentCrash(
            interview_id=event.interview_id,
            candidate_name=candidate.full_name,
            phase=str(event.detail.get("phase", "unknown")),
            error_type=str(event.detail.get("error_type", "unknown")),
            error=str(event.detail.get("error", "no detail recorded")),
            at=event.recorded_at,
        )
        for event, candidate in crash_rows
    ]

    # percentile_cont is an ordered-set aggregate, so the ordering goes in
    # WITHIN GROUP rather than in the ORDER BY of the surrounding query.
    p50 = func.percentile_cont(0.5).within_group(LLMCall.latency_ms.asc())
    p95 = func.percentile_cont(0.95).within_group(LLMCall.latency_ms.asc())
    model_rows = (
        await db.execute(
            select(
                LLMCall.model,
                LLMCall.purpose,
                LLMCall.prompt_version,
                func.count(),
                func.count().filter(LLMCall.status != "ok"),
                p50,
                p95,
                func.avg(LLMCall.attempts),
                func.sum(LLMCall.cost_usd),
            )
            .where(LLMCall.created_at >= since)
            .group_by(LLMCall.model, LLMCall.purpose, LLMCall.prompt_version)
            .order_by(func.sum(LLMCall.cost_usd).desc())
        )
    ).all()
    models = [
        ModelStat(
            model=model,
            purpose=purpose,
            prompt_version=version,
            calls=int(calls),
            errors=int(errors),
            p50_ms=int(median or 0),
            p95_ms=int(tail or 0),
            avg_attempts=round(float(attempts or 1.0), 2),
            cost_usd=round(float(cost or 0.0), 4),
        )
        for model, purpose, version, calls, errors, median, tail, attempts, cost in model_rows
    ]

    cost_rows = (
        await db.execute(
            select(LLMCall.purpose, func.sum(LLMCall.cost_usd), func.count())
            .where(LLMCall.created_at >= since)
            .group_by(LLMCall.purpose)
            .order_by(func.sum(LLMCall.cost_usd).desc())
        )
    ).all()
    cost_by_purpose = [
        CostSlice(key=purpose, cost_usd=round(float(cost or 0.0), 4), calls=int(calls))
        for purpose, cost, calls in cost_rows
    ]

    return OpsOverview(
        since=since,
        days=days,
        pipeline=pipeline,
        failures=failures,
        crashes=crashes,
        models=models,
        cost_by_purpose=cost_by_purpose,
        total_cost_usd=round(sum(slice_.cost_usd for slice_ in cost_by_purpose), 4),
        llm_calls=sum(stat.calls for stat in models),
        llm_errors=sum(stat.errors for stat in models),
    )


@router.get("/ops/llm-errors", response_model=list[LLMError])
async def ops_llm_errors(
    db: AsyncSession = Depends(get_session),
    days: int = Query(default=7, ge=1, le=90),
    limit: int = Query(default=40, ge=1, le=200),
) -> list[LLMError]:
    """The actual provider errors behind the failure counts, newest first."""
    rows = (
        await db.execute(
            select(LLMCall)
            .where(
                LLMCall.created_at >= utc_now() - timedelta(days=days),
                LLMCall.status != "ok",
            )
            .order_by(LLMCall.created_at.desc())
            .limit(limit)
        )
    ).scalars()
    return [
        LLMError(
            purpose=call.purpose,
            model=call.model,
            prompt_version=call.prompt_version,
            attempts=call.attempts,
            error=call.error or "no detail recorded",
            at=call.created_at,
        )
        for call in rows
    ]


class IssueGroup(StrictModel):
    kind: str
    title: str
    severity: Literal["error", "warning"]
    source: Literal["backend", "agent", "browser"]
    message: str
    count: int
    first_seen: datetime
    last_seen: datetime
    interview_id: str | None


_SOURCES: dict[str, Literal["backend", "agent", "browser"]] = {
    "backend": "backend",
    "agent": "agent",
    "browser": "browser",
}


@router.get("/ops/issues", response_model=list[IssueGroup])
async def ops_issues(
    db: AsyncSession = Depends(get_session),
    days: int = Query(default=7, ge=1, le=90),
) -> list[IssueGroup]:
    """Everything that went wrong, grouped by what and why, newest first."""
    groups = await grouped_issues(db, days=days)
    return [
        IssueGroup(
            kind=group.kind,
            title=group.title,
            severity="warning" if group.severity == "warning" else "error",
            source=_SOURCES.get(group.source, "browser"),
            message=group.message,
            count=group.count,
            first_seen=group.first_seen,
            last_seen=group.last_seen,
            interview_id=group.interview_id,
        )
        for group in groups
    ]


class ProviderStatus(StrictModel):
    name: str
    state: Literal["ok", "failing", "not_configured"]
    detail: str


@router.get("/ops/providers", response_model=list[ProviderStatus])
async def ops_providers(refresh: bool = Query(default=False)) -> list[ProviderStatus]:
    """Whether each API key and service this deployment depends on works now."""
    return [
        ProviderStatus(name=item.name, state=item.state, detail=item.detail)
        for item in await provider_health(refresh=refresh)
    ]


class IssueReport(StrictModel):
    kind: str = Field(max_length=60)
    message: str = Field(max_length=2000)


@router.post("/ops/issues/report", status_code=204)
async def report_console_issue(body: IssueReport) -> None:
    """An error the recruiter console caught in the browser."""
    kind = body.kind if body.kind in CONSOLE_KINDS else "console_error"
    await record_issue(kind, body.message, source="browser")


__all__ = ["router"]
