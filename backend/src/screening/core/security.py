"""Recruiter session tokens.

A session is a signed JWT in an HttpOnly cookie — no server-side session store,
because there is nothing to store beyond the recruiter's identity and Postgres
already has that. The cost of that choice is that a session cannot be revoked
before it expires, which is why the lifetime is hours rather than weeks.

Only recruiters have sessions. Candidates authenticate with a single-use invite
token and never receive a cookie; keeping the two mechanisms entirely separate
is what makes it reviewable that a candidate link can never become staff access.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from screening.core.config import settings
from screening.core.errors import AuthenticationError

ALGORITHM = "HS256"
# Distinguishes a session token from any other JWT this key might ever sign.
AUDIENCE = "screening.recruiter"


def issue_session(*, recruiter_id: str, email: str) -> tuple[str, datetime]:
    """Return ``(token, expires_at)`` for a signed-in recruiter."""
    expires_at = datetime.now(UTC) + timedelta(hours=settings.session_ttl_hours)
    token = jwt.encode(
        {
            "sub": recruiter_id,
            "email": email,
            "aud": AUDIENCE,
            "iat": datetime.now(UTC),
            "exp": expires_at,
        },
        settings.secret_key.get_secret_value(),
        algorithm=ALGORITHM,
    )
    return token, expires_at


def read_session(token: str) -> dict[str, Any]:
    """Verify a session token, or refuse.

    Every failure — bad signature, expired, wrong audience — surfaces the same
    way. A caller cannot distinguish them and does not need to; all of them mean
    sign in again.
    """
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.secret_key.get_secret_value(),
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
        )
    except jwt.PyJWTError as exc:
        raise AuthenticationError("your session is not valid; please sign in again") from exc

    if not payload.get("sub"):
        raise AuthenticationError("your session is not valid; please sign in again")
    return payload


__all__ = ["ALGORITHM", "AUDIENCE", "issue_session", "read_session"]
