"""Candidate interview links.

The plaintext token exists twice: in the response that mints it, and in the URL
the candidate is emailed. It is never written down here — only its SHA-256 hash
is stored, so a database leak yields no working links. Lookup is by hash, which
is why the column is unique and indexed.

Hashing is a bare SHA-256 rather than a password KDF on purpose. These tokens
are 256 bits of ``secrets`` output, not a human-chosen secret; there is no
dictionary to slow an attacker down against, and a KDF here would only add
latency to every join.

"Single use" is scoped to *starting* an interview, not to opening the page. A
candidate whose connection drops has to be able to come back, so a consumed
token still works while their interview is in progress and stops working the
moment it is not.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from screening.core.config import settings
from screening.schemas.common import utc_now

# 32 bytes of entropy, URL-safe. Long enough that guessing is not a threat
# model; short enough to survive an email client without wrapping.
TOKEN_BYTES = 32


def mint_token() -> tuple[str, str]:
    """Return ``(plaintext, hash)``. The plaintext is never persisted."""
    token = secrets.token_urlsafe(TOKEN_BYTES)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def expiry_from_now() -> datetime:
    return utc_now() + timedelta(hours=settings.invite_ttl_hours)


def candidate_url(token: str) -> str:
    return f"{settings.candidate_app_url}/interview?t={token}"


__all__ = ["TOKEN_BYTES", "candidate_url", "expiry_from_now", "hash_token", "mint_token"]
