"""Shared request dependencies.

``current_recruiter`` is the single gate on the recruiter plane. Every route
that touches candidate data takes it, so "is this request allowed" is answered
in one place rather than restated per handler.
"""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from screening.core.errors import AuthenticationError
from screening.core.security import read_session
from screening.db.models import Recruiter
from screening.db.session import get_session

SESSION_COOKIE = "screening_session"
OAUTH_STATE_COOKIE = "screening_oauth_state"


async def current_recruiter(
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> Recruiter:
    """The signed-in recruiter, or a 401.

    The row is re-read on every request rather than trusted from the cookie, so
    deactivating someone takes effect immediately instead of whenever their
    session happens to expire.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise AuthenticationError("please sign in")

    payload = read_session(token)
    recruiter = (
        await db.execute(select(Recruiter).where(Recruiter.id == payload["sub"]))
    ).scalar_one_or_none()

    if recruiter is None or not recruiter.is_active:
        raise AuthenticationError("your account is no longer active")
    return recruiter


__all__ = ["OAUTH_STATE_COOKIE", "SESSION_COOKIE", "current_recruiter"]
