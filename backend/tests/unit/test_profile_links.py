"""The GitHub link the recruiter forgot to type.

It is usually printed on the CV, and a candidate whose recruiter skipped the
field used to silently get no code questions at all. What matters here is the
order of trust: a URL a human typed has been checked by a human, and one an
LLM lifted off a résumé has not.
"""

from __future__ import annotations

from screening.schemas.common import SeniorityLevel
from screening.schemas.profile import CandidateLinks, CandidateProfile, Experience
from screening.services.preparation.pipeline import select_github_url


def _profile(links: CandidateLinks | None) -> CandidateProfile:
    return CandidateProfile(
        full_name="Priya Nair",
        total_experience_years=8,
        inferred_seniority=SeniorityLevel.SENIOR,
        experiences=[Experience(organisation="Acme", title="Engineer", summary="Built billing.")],
        links=links,
    )


def test_links_hold_a_github_url() -> None:
    links = CandidateLinks(
        github="https://github.com/priyanair",
        portfolio="https://priyanair.dev",
        other=["https://speakerdeck.com/priyanair"],
    )

    assert _profile(links).links == links


def test_a_profile_without_links_is_fine() -> None:
    """Most résumés print nothing, and that path has to stay first-class."""
    assert _profile(None).links is None


def test_the_supplied_url_wins_over_the_extracted_one() -> None:
    chosen = select_github_url("https://github.com/typed-by-recruiter", "github.com/off-the-cv")

    assert chosen == ("https://github.com/typed-by-recruiter", "recruiter")


def test_the_extracted_url_is_used_when_nothing_was_supplied() -> None:
    chosen = select_github_url(None, "github.com/off-the-cv")

    assert chosen is not None
    assert chosen.url == "github.com/off-the-cv"
    assert chosen.source == "resume"


def test_an_extracted_url_that_is_not_a_github_account_is_ignored() -> None:
    assert select_github_url(None, "https://gitlab.com/priyanair") is None
    assert select_github_url(None, "see my profile on GitHub") is None
    assert select_github_url(None, "https://github.com") is None


def test_no_link_anywhere_means_no_fetch() -> None:
    assert select_github_url(None, None) is None
