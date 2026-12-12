"""The invitation makes promises to a candidate; they have to be true.

Every claim in this email is one a candidate could hold us to. The length, the
expiry and the link all come from the same configuration that governs the
interview itself, so a copy edit cannot quietly make the email say something
the system does not do.
"""

from __future__ import annotations

from screening.core.config import settings
from screening.services.interviews.invite_email import compose, expires_in_days

URL = "http://localhost:3000/interview?t=abc123"


def _email(**overrides: object) -> object:
    kwargs: dict[str, object] = {
        "candidate_name": "Priya Nair",
        "role_title": "Senior Backend Engineer",
        "scheduled_minutes": 25,
        "invite_url": URL,
        "recruiter_name": "Ratik",
        "expires_in_days": 7,
    }
    kwargs.update(overrides)
    return compose(**kwargs)  # type: ignore[arg-type]


def test_the_link_appears_in_the_body_and_on_its_own() -> None:
    email = _email()

    assert URL in email.body  # type: ignore[attr-defined]
    # Also exposed bare, because recruiters paste the link into an existing
    # thread more often than they send the whole message.
    assert email.url == URL  # type: ignore[attr-defined]


def test_it_greets_by_first_name_not_full_name() -> None:
    assert "Hi Priya," in _email().body  # type: ignore[attr-defined]


def test_a_single_word_name_still_works() -> None:
    assert "Hi Priya," in _email(candidate_name="Priya").body  # type: ignore[attr-defined]


def test_the_stated_length_matches_the_interview() -> None:
    """A link promising 25 minutes for a 40-minute interview is a small lie."""
    email = _email(scheduled_minutes=40)

    assert "40 minutes" in email.body  # type: ignore[attr-defined]
    assert "40 minutes" in email.subject  # type: ignore[attr-defined]


def test_it_states_the_things_a_candidate_needs_to_consent_meaningfully() -> None:
    body = _email().body.lower()  # type: ignore[attr-defined]

    assert "recorded" in body
    assert "decline" in body
    # The whole product claim: a human decides.
    assert "a person on the hiring team reads" in body
    assert "picks up where" in body


def test_it_says_plainly_that_nothing_scores_them() -> None:
    """Assert the claim, not the absence of a word.

    Banning the substring "score" fails the sentence that makes the promise —
    "Nothing scores you automatically" is the message, not a violation of it.
    """
    body = _email().body.lower()  # type: ignore[attr-defined]

    assert "nothing scores you automatically" in body
    # What must never appear is a verdict addressed to the candidate.
    for phrase in ("you scored", "your rating", "shortlisted", "pass or fail", "ranked"):
        assert phrase not in body


def test_expiry_is_whole_days_and_never_zero() -> None:
    """Rounding up would promise a link that is already dead."""
    days = expires_in_days()

    assert days == max(1, settings.invite_ttl_hours // 24)
    assert days >= 1
