"""What Google has to prove before a session is issued.

Sign-in used to be an email box: type any address on the company domain and you
were in, as that person. These are the checks that replaced it, and each one is
the difference between "this address ends in example.com" and "Google says
this human owns this Workspace account".
"""

from __future__ import annotations

import time

import jwt
import pytest

from screening.core.errors import AuthenticationError
from screening.services.auth import authorisation_url, claims_from, new_state

AUDIENCE = "test-client.apps.googleusercontent.com"


def _id_token(**overrides: object) -> str:
    claims = {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "sub": "10769150350006150715113082367",
        "email": "ratik@example.com",
        "email_verified": True,
        "hd": "example.com",
        "name": "Ratik Arora",
        "exp": int(time.time()) + 600,
        "iat": int(time.time()),
    }
    claims.update(overrides)
    return jwt.encode(claims, "signature-is-not-checked-here", algorithm="HS256")


def test_a_valid_workspace_identity_is_accepted() -> None:
    claims = claims_from(_id_token(), audience=AUDIENCE)
    assert claims["email"] == "ratik@example.com"
    assert claims["sub"]


def test_a_personal_gmail_claiming_a_company_address_is_refused() -> None:
    """The whole reason `hd` is checked and `email` alone is not.

    Anyone can create a Google account and set a display email; nobody outside
    the Workspace can produce its hosted-domain claim.
    """
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(hd=None), audience=AUDIENCE, any_account=False)
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(hd="gmail.com"), audience=AUDIENCE, any_account=False)


def test_an_unverified_email_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(email_verified=False), audience=AUDIENCE)


def test_a_token_minted_for_another_application_is_refused() -> None:
    """An id_token is only ours if its audience is our client."""
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(aud="some-other-app.apps.googleusercontent.com"), audience=AUDIENCE)


def test_an_expired_token_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(exp=int(time.time()) - 3600), audience=AUDIENCE)


def test_a_token_from_the_wrong_issuer_is_refused() -> None:
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(iss="https://evil.example.com"), audience=AUDIENCE)


def test_garbage_is_refused_rather_than_crashing() -> None:
    with pytest.raises(AuthenticationError):
        claims_from("not-a-token", audience=AUDIENCE)


def test_the_authorisation_url_carries_state_and_pins_the_workspace() -> None:
    state = new_state()
    url = authorisation_url(state, any_account=False)
    assert f"state={state}" in url
    assert "hd=example.com" in url
    assert "response_type=code" in url


def test_each_state_is_unique() -> None:
    assert len({new_state() for _ in range(50)}) == 50


# --- local development: any Google account ------------------------------------


def test_locally_a_personal_gmail_may_sign_in() -> None:
    claims = claims_from(
        _id_token(email="someone@gmail.com", hd=None), audience=AUDIENCE, any_account=True
    )
    assert claims["email"] == "someone@gmail.com"


def test_any_account_mode_still_requires_a_verified_email() -> None:
    with pytest.raises(AuthenticationError):
        claims_from(_id_token(hd=None, email_verified=False), audience=AUDIENCE, any_account=True)


def test_any_account_mode_drops_the_workspace_pin_from_the_chooser() -> None:
    assert "hd=" not in authorisation_url(new_state(), any_account=True)


def test_any_account_mode_can_never_be_on_outside_local() -> None:
    """A recruiter session reads every candidate's data; a deployment that let
    any Google user in would hand it to strangers."""
    from screening.core.config import Settings

    staging = Settings(app_env="staging", allow_any_google_account=True)
    assert staging.any_google_account is False
    with pytest.raises(RuntimeError, match="allow_any_google_account"):
        staging.validate_for_production()
    local = Settings(app_env="local", allow_any_google_account=True)
    assert local.any_google_account is True
