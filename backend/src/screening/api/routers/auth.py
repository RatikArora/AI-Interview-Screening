"""Recruiter sign-in.

The only unauthenticated routes on the recruiter plane, and the only place a
session cookie is ever set.
"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from screening.api.dependencies import SESSION_COOKIE, current_recruiter
from screening.core.config import settings
from screening.core.errors import AuthenticationError
from screening.core.logging import get_logger
from screening.core.security import issue_session
from screening.db.models import Recruiter
from screening.db.session import get_session
from screening.schemas.common import StrictModel, utc_now
from screening.services import audit
from screening.services.auth import (
    authorisation_url,
    authorise_email,
    exchange_code,
    new_state,
    sso_configured,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

# Holds the OAuth state across the round trip to Google and no longer.
STATE_COOKIE = "screening_oauth_state"


class SignedInRecruiter(StrictModel):
    id: str
    email: str
    full_name: str


def _set_cookie(response: Response, name: str, value: str, *, max_age: int) -> None:
    """Set a cookie with the hardening every cookie here needs.

    Secure is off locally only because local development is plain HTTP; every
    other flag holds everywhere. SameSite=lax keeps the cookie usable for
    ordinary top-level navigation to this origin without going as far as
    None, which would send it along with any cross-site request at all.
    """
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=not settings.is_local,
        samesite="lax",
        path="/",
    )


async def _establish(
    db: AsyncSession,
    *,
    email: str,
    full_name: str | None,
    google_subject: str | None,
    method: str,
) -> tuple[Recruiter, str]:
    """Find or create the recruiter and mint their session.

    Provisioning on first sight is safe only because everything above this has
    already proved the person owns a company address; it is not registration.
    """
    recruiter = (
        await db.execute(select(Recruiter).where(Recruiter.email == email))
    ).scalar_one_or_none()
    if recruiter is None:
        recruiter = Recruiter(email=email, full_name=full_name or email.split("@")[0].title())
        db.add(recruiter)
        await db.flush()

    if not recruiter.is_active:
        await audit.record(
            db,
            actor=None,
            action=audit.Action.SIGN_IN_REFUSED,
            entity_type="recruiter",
            entity_id=recruiter.id,
            reason="deactivated",
            email=email,
        )
        await db.commit()
        raise AuthenticationError("your account is no longer active")

    # Google is the source of truth for both once SSO is on: people change
    # their display name, and the subject ties the row to one Google identity.
    if full_name:
        recruiter.full_name = full_name
    if google_subject:
        recruiter.google_subject = google_subject
    recruiter.last_login_at = utc_now()

    token, _ = issue_session(recruiter_id=recruiter.id, email=recruiter.email)
    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.SIGNED_IN,
        entity_type="recruiter",
        entity_id=recruiter.id,
        method=method,
    )
    await db.commit()
    logger.info("recruiter_signed_in", recruiter_id=recruiter.id, method=method)
    return recruiter, token


@router.get("/google/start")
async def google_start(response: Response) -> RedirectResponse:
    """Send the browser to Google, remembering a state we can match on return."""
    if not sso_configured():
        raise AuthenticationError(
            "Google sign-in is not configured. Set google_client_id and "
            "google_client_secret, and add the redirect URI to the OAuth client."
        )
    state = new_state()
    redirect = RedirectResponse(authorisation_url(state), status_code=307)
    # Short-lived and not readable by scripts. It only has to survive the trip
    # to Google and back.
    _set_cookie(redirect, STATE_COOKIE, state, max_age=600)
    return redirect


@router.get("/google/callback")
async def google_callback(
    request: Request,
    state: str = "",
    code: str = "",
    db: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Google's return leg: verify the state, exchange the code, start a session."""
    expected = request.cookies.get(STATE_COOKIE)
    # Compared in constant time and required to be present: a callback whose
    # state we never issued is someone else's sign-in being handed to us.
    if not expected or not state or not secrets.compare_digest(expected, state):
        raise AuthenticationError("That sign-in link has expired. Please try again.")
    if not code:
        raise AuthenticationError("Google sign-in was cancelled.")

    claims = await exchange_code(code)
    email = authorise_email(str(claims.get("email", "")))
    recruiter, token = await _establish(
        db,
        email=email,
        full_name=str(claims.get("name") or "") or None,
        google_subject=str(claims.get("sub") or "") or None,
        method="google",
    )

    landing = RedirectResponse(settings.console_url, status_code=303)
    _set_cookie(landing, SESSION_COOKIE, token, max_age=settings.session_ttl_hours * 3600)
    landing.delete_cookie(STATE_COOKIE, path="/")
    logger.info("google_sign_in_complete", recruiter_id=recruiter.id)
    return landing


# There was a POST /signin here: type any address on the company domain and you
# had a session, as anyone on it, with no proof you owned it. It was gated on
# `is_local`, which made it safe in production and still wrong — a laptop with a
# copy of the database is where real candidate transcripts get read, and "I am
# ratik@example.com" was the entire authentication. Google is now the only way
# in, on every environment, so there is one door to reason about instead of two.


@router.get("/me", response_model=SignedInRecruiter)
async def me(recruiter: Recruiter = Depends(current_recruiter)) -> SignedInRecruiter:
    return SignedInRecruiter(id=recruiter.id, email=recruiter.email, full_name=recruiter.full_name)


class AuthMode(StrictModel):
    """What the sign-in screen should offer.

    `google` is now the only way in, so this reports whether the OAuth client is
    configured at all — a false here means nobody can sign in, which is a
    deployment fault worth showing plainly rather than a second option to fall
    back to.
    """

    google: bool
    domain: str


@router.get("/mode", response_model=AuthMode)
async def mode() -> AuthMode:
    # Empty when any Google account may sign in (local only), so the screen
    # does not name a Workspace that is not being enforced.
    domain = "" if settings.any_google_account else settings.allowed_email_domain
    return AuthMode(google=sso_configured(), domain=domain)


@router.post("/logout")
async def logout(
    recruiter: Recruiter = Depends(current_recruiter),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Clear the session cookie, and record who left.

    The token stays valid until it expires — it is stateless and there is
    nothing to revoke. That is the trade-off a short TTL pays for.
    """
    await audit.record(
        db,
        actor=recruiter,
        action=audit.Action.SIGNED_OUT,
        entity_type="recruiter",
        entity_id=recruiter.id,
    )
    await db.commit()
    response = JSONResponse({"signed_out": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


__all__ = ["router"]
