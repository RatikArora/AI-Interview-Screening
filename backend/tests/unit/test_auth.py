"""Session tokens and who is allowed in.

These are the checks standing between an external person and every candidate's
personal data, so the failure modes are pinned down rather than trusted to read
correctly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest

from screening.core.config import settings
from screening.core.errors import AuthenticationError
from screening.core.security import AUDIENCE, issue_session, read_session
from screening.services.auth import authorise_email

# --- sessions ---------------------------------------------------------------


def test_a_session_round_trips() -> None:
    token, expires_at = issue_session(recruiter_id="rec_1", email="ratik@example.com")
    payload = read_session(token)

    assert payload["sub"] == "rec_1"
    assert payload["email"] == "ratik@example.com"
    assert expires_at > datetime.now(UTC)


def test_a_session_signed_with_another_key_is_refused() -> None:
    forged = jwt.encode(
        {
            "sub": "rec_1",
            "aud": AUDIENCE,
            "exp": datetime.now(UTC) + timedelta(hours=1),
        },
        "not-our-secret",
        algorithm="HS256",
    )

    with pytest.raises(AuthenticationError):
        read_session(forged)


def test_an_expired_session_is_refused() -> None:
    stale = jwt.encode(
        {
            "sub": "rec_1",
            "aud": AUDIENCE,
            "exp": datetime.now(UTC) - timedelta(seconds=1),
        },
        settings.secret_key.get_secret_value(),
        algorithm="HS256",
    )

    with pytest.raises(AuthenticationError):
        read_session(stale)


def test_a_token_for_another_audience_is_refused() -> None:
    """A candidate-facing token must never be accepted as staff access."""
    other = jwt.encode(
        {
            "sub": "rec_1",
            "aud": "some.other.audience",
            "exp": datetime.now(UTC) + timedelta(hours=1),
        },
        settings.secret_key.get_secret_value(),
        algorithm="HS256",
    )

    with pytest.raises(AuthenticationError):
        read_session(other)


# --- who is allowed to sign in ----------------------------------------------


def test_an_address_on_the_allowed_domain_is_admitted() -> None:
    assert authorise_email("ratik@example.com") == "ratik@example.com"


def test_case_and_surrounding_whitespace_are_normalised() -> None:
    assert authorise_email("  Ratik@Example.COM  ") == "ratik@example.com"


def test_another_domain_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        authorise_email("someone@gmail.com", any_account=False)


def test_a_lookalike_domain_is_refused() -> None:
    """A near miss on the domain is the whole access-control model missing."""
    with pytest.raises(AuthenticationError):
        authorise_email("attacker@example.com.evil.com", any_account=False)


def test_an_empty_address_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        authorise_email("")


def test_an_address_with_no_at_sign_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        authorise_email("example.com", any_account=False)


def test_locally_any_verified_address_may_hold_a_session() -> None:
    assert authorise_email("  Someone@Gmail.com ", any_account=True) == "someone@gmail.com"
    with pytest.raises(AuthenticationError):
        authorise_email("not-an-address", any_account=True)
