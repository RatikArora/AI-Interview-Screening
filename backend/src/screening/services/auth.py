"""Google Workspace sign-in for recruiters.

This was email-only for a while: type any address ending in the company domain
and you had a session, with a recruiter row provisioned on first sight. The
domain check was the entire access-control model, so anyone who could reach the
app could sign in as anyone whose work address they could guess — and every
candidate report and recording is behind that one check.

Google now says who the person is. The domain check stays, as a second gate
behind Google's own verification rather than in place of it: we require both a
verified email and the `hd` (hosted domain) claim, because a personal Gmail
account can set any `email` it likes but cannot claim to be inside a Workspace
it does not belong to.

The id_token is decoded without signature verification, which is correct here
and only here: it arrives in the body of a TLS request we made directly to
Google's token endpoint with our own client secret, so there is no untrusted
party in between to forge it. `aud`, `iss` and expiry are still checked, because
a token meant for a different client is not ours to accept.
"""

from __future__ import annotations

import re
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from screening.core.config import settings
from screening.core.errors import AuthenticationError
from screening.core.logging import get_logger

logger = get_logger(__name__)

_AUTHORISE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a secret
_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
# Ten seconds of tolerance for clock skew between us and Google.
_LEEWAY_SECONDS = 10


def sso_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret.get_secret_value())


def new_state() -> str:
    """Opaque, single-use, and carried in a cookie so the callback can match it.

    Without it, an attacker can hand someone a callback URL bearing their own
    authorization code and land that person in the attacker's account.
    """
    return secrets.token_urlsafe(32)


def authorisation_url(state: str, *, any_account: bool | None = None) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    if not _any_account(any_account):
        # Restricts the account chooser to the company's Workspace. A
        # convenience, not a control — `hd` is verified again below.
        params["hd"] = settings.allowed_email_domain
    return f"{_AUTHORISE_URL}?" + urlencode(params)


def _any_account(override: bool | None) -> bool:
    """`settings.any_google_account`, injectable because Settings is frozen."""
    return settings.any_google_account if override is None else override


async def exchange_code(code: str) -> dict[str, Any]:
    """Swap the authorization code for the signed-in identity."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            _TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret.get_secret_value(),
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if response.status_code != 200:
        logger.warning("google_token_exchange_failed", status=response.status_code)
        raise AuthenticationError("Google sign-in failed. Please try again.")

    id_token = response.json().get("id_token")
    if not id_token:
        raise AuthenticationError("Google sign-in failed. Please try again.")
    return claims_from(id_token)


def claims_from(
    id_token: str, *, audience: str | None = None, any_account: bool | None = None
) -> dict[str, Any]:
    """Validated claims. Separated from the HTTP call so it can be tested.

    `audience` is injectable because Settings is frozen, and these checks are
    the ones most worth having tests for.
    """
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token,
            # Every check has to be named. PyJWT turns the rest off when
            # `verify_signature` is False, so a decode that only asked for
            # `verify_aud` silently accepted expired tokens and tokens from
            # any issuer at all — caught by the two tests beside this.
            options={
                "verify_signature": False,
                "verify_aud": True,
                "verify_iss": True,
                "verify_exp": True,
                "require": ["aud", "iss", "exp", "email"],
            },
            audience=audience or settings.google_client_id,
            issuer=_ISSUERS,
            leeway=_LEEWAY_SECONDS,
            algorithms=["RS256"],
        )
    except jwt.InvalidTokenError as exc:
        logger.warning("google_id_token_rejected", error=str(exc)[:200])
        raise AuthenticationError("Google sign-in failed. Please try again.") from exc

    if not claims.get("email_verified"):
        raise AuthenticationError("Your Google account has no verified email address.")

    if _any_account(any_account):
        return claims

    domain = settings.allowed_email_domain.lower()
    if str(claims.get("hd", "")).lower() != domain:
        logger.warning("sign_in_refused_wrong_workspace", hd=str(claims.get("hd"))[:64])
        raise AuthenticationError(f"Only {domain} accounts can sign in here")

    return claims


# Not RFC 5322 — just enough to reject empty strings, missing "@" and missing
# a TLD before the domain check below does the access-control work.
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def authorise_email(email: str, *, any_account: bool | None = None) -> str:
    """The normalised address, or a refusal.

    Still the last word on which addresses may hold a session, but no longer
    the only one: Google has already proved the person owns this address and
    belongs to the Workspace before this is reached.
    """
    normalised = email.strip().lower()
    if not EMAIL_PATTERN.match(normalised):
        raise AuthenticationError("enter a valid email address")

    if _any_account(any_account):
        return normalised

    domain = settings.allowed_email_domain.lower()
    if not normalised.endswith(f"@{domain}"):
        logger.warning("sign_in_refused_wrong_domain", email=normalised)
        raise AuthenticationError(f"Only {domain} accounts can sign in here")

    return normalised


__all__ = [
    "authorisation_url",
    "authorise_email",
    "claims_from",
    "exchange_code",
    "new_state",
    "sso_configured",
]
