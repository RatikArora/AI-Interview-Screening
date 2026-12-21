"""Candidate routes.

The candidate plane is reachable by anyone with a link, so it is written as if
it were public. It shares nothing with the recruiter plane: no session, no
recruiter data, and a room token scoped to exactly one room.

An interview is identified by its invite token, never by its id. Ids appear in
recruiter URLs and logs, and a plane that accepted one would let anybody who saw
one join the interview it belongs to.

Errors here are deliberately uniform. A bad token, an expired token, a consumed
token and a token for an interview that was cancelled all return the same
message, because distinguishing them tells an attacker which guesses were close.
"""

from __future__ import annotations

import hashlib
from datetime import datetime

import redis.asyncio as redis
from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from screening.core.config import settings
from screening.core.errors import (
    ConsentRequiredError,
    InterviewerUnavailableError,
    InviteError,
    RateLimitError,
    RealtimeError,
)
from screening.core.logging import get_logger
from screening.db.models import Candidate, Interview, Role
from screening.db.session import get_session
from screening.domain.state_machine import EndReason
from screening.schemas.common import StrictModel, utc_now
from screening.services import audit
from screening.services.interviews.invites import hash_token
from screening.services.interviews.livekit import candidate_token, ensure_interviewer_dispatched
from screening.services.interviews.loader import CONSENT_TEXT_VERSION
from screening.services.interviews.status import JOINABLE, InterviewStatus
from screening.services.issues import BROWSER_KINDS, record_issue

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/interview", tags=["candidate"])

# One message for every rejection. See the module docstring.
_REJECTED = "This interview link is not valid. Please ask your recruiter for a new one."

# Generous: a real candidate joins once, or a handful of times across a
# reconnect. This only stops a loop.
JOIN_RATE_LIMIT = 60
JOIN_RATE_WINDOW_SECONDS = 60


class JoinRequest(StrictModel):
    token: str


async def _throttle(request: JoinRequest) -> None:
    """Cap attempts per invite link.

    Tokens carry 256 bits of entropy so guessing is not a real threat; this
    exists so a broken client in a retry loop, or someone replaying a link,
    cannot hammer LiveKit dispatch on our behalf. Redis being unavailable lets
    the request through — a rate limiter should not be able to take the
    candidate plane down.

    Keyed on the link rather than the source address. Every request reaches us
    through Vercel's rewrite and then Railway's edge, and uvicorn's
    ``forwarded_allow_ips`` defaults to 127.0.0.1, so ``request.client.host``
    was the same internal address for every candidate alive — one shared bucket
    of twenty joins a minute, where a single looping client locked out
    everybody else. The forwarding header is no better: behind two proxies
    neither end of it is both trustworthy and specific to the candidate.

    The link is the right unit anyway. It is what the retry loop and the replay
    both hold, it cannot be forged, and the expensive thing being protected —
    LiveKit dispatch — only happens for a token that already validated.
    """
    key = f"ratelimit:join:{hash_token(request.token)}"
    try:
        redis_client = redis.from_url(settings.redis_url)
        try:
            attempts = await redis_client.incr(key)
            if attempts == 1:
                await redis_client.expire(key, JOIN_RATE_WINDOW_SECONDS)
        finally:
            await redis_client.aclose()
    except Exception as exc:
        logger.warning("rate_limit_unavailable", error=str(exc))
        return

    if attempts > JOIN_RATE_LIMIT:
        # Truncated hash, never the token: this line identifies which link is
        # looping without putting a working invite in the log.
        logger.info("join_rate_limited", link=hash_token(request.token)[:12])
        raise RateLimitError("Too many attempts. Please wait a minute and try again.")


async def _interview_for(db: AsyncSession, token: str) -> Interview:
    """Resolve an invite token to its interview, or refuse uniformly.

    Every rejection reason returns the same message. Distinguishing "expired"
    from "already used" from "no such token" tells an attacker which guesses
    were close.
    """
    interview = (
        await db.execute(select(Interview).where(Interview.invite_token_hash == hash_token(token)))
    ).scalar_one_or_none()
    if interview is None:
        raise InviteError(_REJECTED)

    now = utc_now()
    if interview.invite_expires_at is not None and interview.invite_expires_at < now:
        logger.info("invite_rejected", interview_id=interview.id, reason="expired")
        raise InviteError(_REJECTED)

    status = InterviewStatus(interview.status)
    # A consumed token still works while the interview is running, so a dropped
    # connection can be rejoined. Once it is over, the link is spent.
    if interview.invite_consumed_at is not None and status is not InterviewStatus.IN_PROGRESS:
        logger.info("invite_rejected", interview_id=interview.id, reason="already_used")
        raise InviteError(_REJECTED)
    if status not in JOINABLE:
        logger.info("invite_rejected", interview_id=interview.id, reason=f"status_{status.value}")
        raise InviteError(_REJECTED)

    return interview


class InterviewStatusResponse(StrictModel):
    """What the lobby needs to render, and nothing that reveals the interview.

    Deliberately excludes anything from the blueprint. The candidate learns
    their name, the role and the length; the questions arrive one at a time
    over the data channel once the interview is running.
    """

    candidate_name: str
    role_title: str
    scheduled_minutes: int
    consent_granted: bool
    consent_declined: bool
    # True when the interview was already under way — the lobby then offers
    # "rejoin" rather than "start".
    in_progress: bool
    retention_days: int


@router.get("/status", response_model=InterviewStatusResponse)
async def interview_status(
    token: str,
    db: AsyncSession = Depends(get_session),
) -> InterviewStatusResponse:
    """Everything the lobby and pre-flight screens need, from the invite token."""
    interview = await _interview_for(db, token)
    row = (
        await db.execute(
            select(Candidate, Role)
            .join(Interview, Interview.candidate_id == Candidate.id)
            .join(Role, Interview.role_id == Role.id)
            .where(Interview.id == interview.id)
        )
    ).first()
    if row is None:  # pragma: no cover - foreign keys forbid this
        raise InviteError(_REJECTED)
    candidate, role = row

    return InterviewStatusResponse(
        candidate_name=candidate.full_name,
        role_title=role.title,
        scheduled_minutes=interview.scheduled_minutes,
        consent_granted=interview.consent_granted_at is not None,
        consent_declined=interview.end_reason == EndReason.CONSENT_DECLINED.value,
        in_progress=InterviewStatus(interview.status) is InterviewStatus.IN_PROGRESS,
        retention_days=settings.candidate_retention_days,
    )


class ConsentTerms(StrictModel):
    """Exactly what the candidate is agreeing to, in the words they will see."""

    version: str
    headline: str
    points: list[str]


class ConsentRequest(StrictModel):
    token: str
    version: str
    accepted: bool


class ConsentRecorded(StrictModel):
    granted_at: datetime
    version: str


@router.get("/consent", response_model=ConsentTerms)
async def consent_terms() -> ConsentTerms:
    """The wording, served rather than hardcoded in the frontend.

    The version recorded against a candidate has to correspond to text we can
    still produce years later. A frontend copy edit would silently break that,
    so the text lives here beside the version it is stamped with.
    """
    return ConsentTerms(
        version=CONSENT_TEXT_VERSION,
        headline="Before we begin, we need your permission to record.",
        points=[
            "Your camera and microphone are recorded for the whole interview.",
            "Your screen is never captured, and nothing outside this tab is seen.",
            "We do note when this tab loses focus and for how long — never what "
            "you switched to. The hiring team sees that alongside the transcript.",
            "The recording and a written transcript are shared with the hiring "
            "team, and used only for this application.",
            "An AI conducts the interview and drafts a summary. A person makes "
            "every decision about your application.",
            # Read from configuration rather than written into the copy: the
            # retention period is enforced by a scheduled job, and a number in
            # a sentence that drifts from the one in the job is a promise we
            # would be quietly breaking.
            f"Kept for {settings.candidate_retention_days // 30} months, then deleted. "
            "You can ask for a copy, or for early deletion, at any time.",
            "You can decline, and you can stop at any point. Declining ends the "
            "interview and a human will follow up with you.",
        ],
    )


@router.post("/consent", response_model=ConsentRecorded)
async def record_consent(
    request: ConsentRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_session),
) -> ConsentRecorded:
    """Record an explicit grant before any media is captured.

    Consent moved here from the spoken flow when video was added: a voice "yes"
    to a sentence someone half-heard is thin evidence for recording a person's
    face. The IP is stored only as a hash — enough to show the grant came from
    the session that took the interview, and useless as a location record.
    """
    interview = await _interview_for(db, request.token)

    if not request.accepted:
        # Recorded, but not terminal. Someone who mis-clicks, or who is refused
        # by their browser's own permission prompt, can go back and accept —
        # the interview is only really abandoned when the invite lapses or the
        # recruiter closes it. A decline that cannot be undone turns a stray
        # click into a lost candidate.
        # Never over a running interview or one already consented to: a stale
        # tab, a double click, or a browser permission error on rejoin would
        # otherwise file a live interview as a refusal.
        if (
            interview.status != InterviewStatus.IN_PROGRESS.value
            and interview.consent_granted_at is None
        ):
            interview.end_reason = EndReason.CONSENT_DECLINED.value
            await db.commit()
            logger.info("consent_declined_preflight", interview_id=interview.id)
        else:
            logger.info("consent_decline_ignored", interview_id=interview.id)
        raise ConsentRequiredError(
            "Thanks for letting us know. Nothing was recorded. You can come back "
            "to this screen if you change your mind, or your recruiter will "
            "follow up with you directly."
        )

    if request.version != CONSENT_TEXT_VERSION:
        # The terms changed while they were reading. Make them read again
        # rather than record agreement to wording they were never shown.
        raise ConsentRequiredError("These terms have been updated. Please review them again.")

    granted = utc_now()
    # A decline is deliberately recoverable, so accepting has to withdraw it.
    # Left set, the lobby reads consent_declined on every later visit and sends
    # someone who has already agreed back to the "you declined" screen — and
    # the recruiter sees a completed interview filed as a refusal.
    if interview.end_reason == EndReason.CONSENT_DECLINED.value:
        interview.end_reason = None
    if interview.consent_granted_at is None:
        interview.consent_granted_at = granted
        interview.consent_text_version = CONSENT_TEXT_VERSION
        interview.consent_ip_hash = _hash_ip(http_request)
    await db.commit()

    logger.info("consent_granted_preflight", interview_id=interview.id)
    return ConsentRecorded(
        granted_at=interview.consent_granted_at or granted,
        version=CONSENT_TEXT_VERSION,
    )


def _hash_ip(request: Request) -> str:
    """Salted with the application secret, so the digest is not a rainbow table lookup."""
    client = request.client.host if request.client else "unknown"
    salted = f"{settings.secret_key.get_secret_value()}:{client}"
    return hashlib.sha256(salted.encode("utf-8")).hexdigest()


class IssueRequest(StrictModel):
    token: str = Field(max_length=200)
    kind: str = Field(max_length=60)
    message: str = Field(max_length=2000)


ISSUE_RATE_LIMIT = 30


@router.post("/issue", status_code=204)
async def report_issue(request: IssueRequest, db: AsyncSession = Depends(get_session)) -> None:
    """Something went wrong in the candidate's browser.

    Accepted only for a token that belongs to a real interview, whatever its
    state, since a failed join is exactly when a report matters most. Capped
    per link, and an unknown token is dropped silently, so this cannot be used
    to fill the table or to probe which tokens exist.
    """
    key = f"ratelimit:issue:{hash_token(request.token)}"
    try:
        redis_client = redis.from_url(settings.redis_url)
        try:
            attempts = await redis_client.incr(key)
            if attempts == 1:
                await redis_client.expire(key, JOIN_RATE_WINDOW_SECONDS)
        finally:
            await redis_client.aclose()
        if attempts > ISSUE_RATE_LIMIT:
            return
    except Exception as exc:
        logger.warning("rate_limit_unavailable", error=str(exc))

    interview_id = (
        await db.execute(
            select(Interview.id).where(Interview.invite_token_hash == hash_token(request.token))
        )
    ).scalar_one_or_none()
    if interview_id is None:
        return
    kind = request.kind if request.kind in BROWSER_KINDS else "browser_error"
    await record_issue(
        kind,
        request.message,
        severity="error",
        source="browser",
        interview_id=interview_id,
    )


class CopyRequest(StrictModel):
    token: str


@router.post("/recording-copy", status_code=202)
async def request_recording_copy(
    request: CopyRequest,
    db: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Log a candidate's request for a copy of their own recording.

    A real right under DPDP and GDPR, not a courtesy, so it leaves a record
    whether or not anyone acts on it promptly. Nothing is sent from here —
    there is no email path in this system — the request surfaces in the
    recruiter console and a person fulfils it.

    Uses the audit log rather than its own table: "who asked for what, and
    when" is exactly what that table is for.
    """
    # Deliberately not routed through _interview_for: that refuses anything not
    # JOINABLE, and this request is made after the interview has ended.
    interview = (
        await db.execute(
            select(Interview).where(Interview.invite_token_hash == hash_token(request.token))
        )
    ).scalar_one_or_none()
    if interview is None:
        raise InviteError(_REJECTED)

    await audit.record(
        db,
        actor=None,
        action=audit.Action.RECORDING_COPY_REQUESTED,
        entity_type="interview",
        entity_id=interview.id,
        requested_by="candidate",
    )
    await db.commit()

    logger.info("recording_copy_requested", interview_id=interview.id)
    return {
        "status": "received",
        "message": (
            "Your request has been logged. Someone from the hiring team will be "
            "in touch about how to receive your recording."
        ),
    }


class JoinResponse(StrictModel):
    """Everything the candidate's browser needs to connect, and nothing else."""

    livekit_url: str
    token: str
    room: str
    candidate_name: str
    role_title: str
    scheduled_minutes: int


@router.post("/join", response_model=JoinResponse)
async def join_interview(
    request: JoinRequest,
    db: AsyncSession = Depends(get_session),
    _: None = Depends(_throttle),
) -> JoinResponse:
    """Exchange an invite token for a room and a room token.

    Refuses until consent is on record, because the interviewer starts recording
    the moment it joins. The status is not advanced here either: ``load_blueprint``
    moves it to IN_PROGRESS when the agent picks up the job, so a candidate who
    opens the page and closes it again has not started an interview.
    """
    interview = await _interview_for(db, request.token)

    if interview.consent_granted_at is None:
        raise ConsentRequiredError("Please review and accept the recording notice before joining.")

    row = (
        await db.execute(
            select(Candidate, Role)
            .join(Interview, Interview.candidate_id == Candidate.id)
            .join(Role, Interview.role_id == Role.id)
            .where(Interview.id == interview.id)
        )
    ).first()
    if row is None:  # pragma: no cover - foreign keys forbid this
        raise InviteError(_REJECTED)
    candidate, role = row

    try:
        room = await ensure_interviewer_dispatched(interview.id)
    except RealtimeError as exc:
        # The raw LiveKit error means nothing to a candidate. Their consent is
        # already on record, so a retry is all they need to do.
        logger.error("interviewer_dispatch_failed", interview_id=interview.id, error=str(exc))
        await record_issue("interviewer_dispatch_failed", str(exc), interview_id=interview.id)
        raise InterviewerUnavailableError(
            "We couldn't start the interviewer just now. Please try again in a minute."
        ) from exc
    interview.livekit_room = room
    if interview.invite_consumed_at is None:
        interview.invite_consumed_at = utc_now()
    await db.commit()

    logger.info("candidate_joining", interview_id=interview.id, room=room)

    return JoinResponse(
        livekit_url=settings.livekit_url,
        token=candidate_token(interview_id=interview.id, candidate_name=candidate.full_name),
        room=room,
        candidate_name=candidate.full_name,
        role_title=role.title,
        scheduled_minutes=interview.scheduled_minutes,
    )


__all__ = ["router"]
