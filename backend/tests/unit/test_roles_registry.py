"""The roles registry, and importing it from the public jobs board.

Two behaviours carry real consequences and are worth pinning: what gets let
through from the job board, and what a re-import is allowed to overwrite. A
posting with no real description produces an interview with nothing to ask
about, and an import that clobbers a parsed competency structure charges for
re-deriving something that did not change.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from screening.api.routers.recruiter import CreateInterviewRequest, _role_for
from screening.core.errors import NotFoundError, ValidationError
from screening.db.models import Role
from screening.services.roles import (
    SOURCE,
    Posting,
    import_postings,
    job_ids,
    plain_text,
    posting_from_page,
)

REAL_DESCRIPTION = (
    "You will own regression testing for each release of our web application. "
    "Build and maintain automated suites, triage incoming bug reports, decide "
    "coverage priorities, and sign off on whether a release is safe to ship. "
    "You will work with engineers across three product teams and own the "
    "quality bar for everything that reaches customers."
)


def _job(**overrides: Any) -> dict[str, Any]:
    job: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Quality Assurance Engineer",
        "occupationalCategory": "Engineering & Quality",
        "description": REAL_DESCRIPTION,
        "jobLocation": {
            "@type": "Place",
            "address": {"@type": "PostalAddress", "addressLocality": "Bangalore, India"},
        },
    }
    job.update(overrides)
    return job


def _page(*blocks: Any) -> str:
    """A job page as the site serves it: the posting rides in ld+json."""
    scripts = "".join(
        f'<script type="application/ld+json">{json.dumps(b)}</script>' for b in blocks
    )
    return f"<html><head>{scripts}</head><body><h1>Job</h1></body></html>"


def _posting_of(*blocks: Any, job_id: str = "cmxposting00000001") -> Posting | None:
    return posting_from_page(_page(*blocks), job_id=job_id)


# --- what comes off the board -------------------------------------------------


def test_listing_links_become_job_ids_once_each_in_order() -> None:
    html = (
        '<a href="/jobs/cmxrday1800bh01qn23kqwjqk">A</a>'
        '<a href="/jobs/cmxrdxem300th01qnp1ns1jik">B</a>'
        '<a href="/jobs/cmxrday1800bh01qn23kqwjqk">A again</a>'
        '<a href="/jobs">all jobs</a>'
    )
    assert job_ids(html) == ["cmxrday1800bh01qn23kqwjqk", "cmxrdxem300th01qnp1ns1jik"]


def test_a_real_posting_is_imported_with_its_department() -> None:
    posting = _posting_of(_job())
    assert posting is not None
    assert posting.title == "Quality Assurance Engineer"
    assert posting.department == "Engineering & Quality"
    assert posting.location == "Bangalore, India"
    assert posting.external_id == "otavo:cmxposting00000001"


def test_the_posting_is_found_among_other_structured_data() -> None:
    """Pages also carry Organization / BreadcrumbList blocks, sometimes as a list."""
    posting = _posting_of({"@type": "Organization", "name": "x"}, [{"@type": "X"}, _job()])
    assert posting is not None


def test_a_page_without_a_posting_is_skipped() -> None:
    assert _posting_of({"@type": "Organization", "name": "x"}) is None
    assert (
        posting_from_page('<script type="application/ld+json">{not json</script>', job_id="x")
        is None
    )


def test_the_apply_anyway_catch_all_is_not_a_role() -> None:
    """A job board can carry one; it has no description to build questions
    from, and it would become an interview about nothing."""
    for title in (
        "Are you an Example Enthusiast? Apply here!",
        "General Application",
        "Zealous to join but can't find a role?",
    ):
        assert _posting_of(_job(title=title)) is None


def test_a_posting_with_a_thin_description_is_skipped() -> None:
    """Preparation cannot derive competencies from a sentence."""
    assert _posting_of(_job(description="<p>Come work with us!</p>")) is None


def test_an_untitled_posting_is_skipped() -> None:
    assert _posting_of(_job(title="  ")) is None


def test_the_id_is_stable_across_imports() -> None:
    """Without it the same opening would be re-added on every import."""
    first, second = _posting_of(_job()), _posting_of(_job())
    assert first is not None and second is not None
    assert first.external_id == second.external_id


def _place(city: str) -> dict[str, Any]:
    return {"address": {"addressLocality": city, "addressCountry": "IN"}}


def test_several_locations_are_joined() -> None:
    posting = _posting_of(_job(jobLocation=[_place("Delhi NCR"), _place("Mumbai")]))
    assert posting is not None
    assert posting.location == "Delhi NCR, IN / Mumbai, IN"


def test_blank_department_and_location_become_absent_rather_than_empty() -> None:
    posting = _posting_of(_job(occupationalCategory="", jobLocation=None))
    assert posting is not None
    assert posting.department is None
    assert posting.location is None


# --- html to prose ------------------------------------------------------------


def test_block_tags_become_line_breaks_and_markup_is_dropped() -> None:
    text = plain_text("<h2>About</h2><p>First line.</p><ul><li>One</li><li>Two</li></ul>")
    assert "<" not in text
    assert "First line." in text
    assert "One" in text and "Two" in text


def test_entities_are_decoded_so_the_model_reads_real_words() -> None:
    assert plain_text("<p>R&amp;D &quot;team&quot; &lt;here&gt;&nbsp;now</p>") == (
        'R&D "team" <here> now'
    )


def test_runs_of_blank_lines_collapse() -> None:
    assert "\n\n\n" not in plain_text("<p>a</p><p></p><p></p><p></p><p>b</p>")


# --- what a re-import may overwrite -------------------------------------------


class _FakeResult:
    def __init__(self, role: Role | None) -> None:
        self._role = role

    def scalar_one_or_none(self) -> Role | None:
        return self._role


class _FakeSession:
    """Just enough AsyncSession for the upsert. The suite avoids a live database
    on purpose; the logic under test is the branching, not the SQL."""

    def __init__(self, existing: Role | None = None) -> None:
        self.existing = existing
        self.added: list[Role] = []

    async def execute(self, _query: object) -> _FakeResult:
        return _FakeResult(self.existing)

    def add(self, row: Role) -> None:
        self.added.append(row)


class _FakeRecruiter:
    id = "recruiter-1"


def _run(session: _FakeSession, postings: list[Posting]) -> tuple[int, int]:
    return asyncio.run(
        import_postings(session, recruiter=_FakeRecruiter(), postings=postings)  # type: ignore[arg-type]
    )


def _posting(**overrides: Any) -> Posting:
    values: dict[str, Any] = {
        "external_id": "posting-1",
        "title": "Quality Assurance Engineer",
        "department": "Engineering & Quality",
        "location": "Bangalore, India",
        "description": REAL_DESCRIPTION,
    }
    values.update(overrides)
    return Posting(**values)


def test_an_unseen_posting_is_added_to_the_registry() -> None:
    session = _FakeSession(existing=None)
    added, updated = _run(session, [_posting()])
    assert (added, updated) == (1, 0)
    [role] = session.added
    assert role.in_registry is True
    assert role.source == SOURCE
    assert role.external_id == "posting-1"


def test_importing_twice_updates_rather_than_duplicating() -> None:
    """Matched on external_id. Without it the picker fills with copies of every
    opening on every import."""
    existing = Role(
        title="Quality Assurance Engineer",
        family="quality",
        seniority="mid",
        description_text=REAL_DESCRIPTION,
        created_by_id="recruiter-1",
        external_id="posting-1",
    )
    session = _FakeSession(existing=existing)
    added, updated = _run(session, [_posting()])
    assert (added, updated) == (0, 1)
    assert session.added == []


def test_an_unchanged_description_keeps_its_parsed_competencies() -> None:
    """Re-deriving them costs money and answers nothing new."""
    existing = Role(
        title="Quality Assurance Engineer",
        family="quality",
        seniority="mid",
        description_text=REAL_DESCRIPTION,
        created_by_id="recruiter-1",
        external_id="posting-1",
        role_spec={"already": "parsed"},
    )
    _run(_FakeSession(existing=existing), [_posting()])
    assert existing.role_spec == {"already": "parsed"}


def test_a_rewritten_description_discards_the_stale_competencies() -> None:
    """The opposite risk: interviewing against a structure derived from a job
    description that no longer exists."""
    existing = Role(
        title="Quality Assurance Engineer",
        family="quality",
        seniority="mid",
        description_text=REAL_DESCRIPTION,
        created_by_id="recruiter-1",
        external_id="posting-1",
        role_spec={"stale": True},
    )
    _run(_FakeSession(existing=existing), [_posting(description=REAL_DESCRIPTION + " Now remote.")])
    assert existing.role_spec is None
    assert existing.description_text.endswith("Now remote.")


def test_a_reopened_role_is_marked_open_again() -> None:
    existing = Role(
        title="Quality Assurance Engineer",
        family="quality",
        seniority="mid",
        description_text=REAL_DESCRIPTION,
        created_by_id="recruiter-1",
        external_id="posting-1",
        is_open=False,
        in_registry=False,
    )
    _run(_FakeSession(existing=existing), [_posting()])
    assert existing.is_open is True
    assert existing.in_registry is True


def test_importing_nothing_changes_nothing() -> None:
    session = _FakeSession(existing=None)
    assert _run(session, []) == (0, 0)
    assert session.added == []


# --- picking a role when an interview is created ------------------------------


def _create_request(**overrides: Any) -> CreateInterviewRequest:
    values: dict[str, Any] = {
        "candidate_name": "Priya Nair",
        "candidate_email": "priya@example.com",
        "resume_text": "x" * 250,
    }
    values.update(overrides)
    return CreateInterviewRequest(**values)


def test_a_pasted_role_is_accepted_but_kept_out_of_the_registry() -> None:
    """An ad-hoc role belongs to one interview. In the registry it would fill
    the picker with every one-off anyone ever typed."""
    role = asyncio.run(
        _role_for(
            _FakeSession(),  # type: ignore[arg-type]
            _create_request(role_title="Contract Data Engineer", job_description=REAL_DESCRIPTION),
            recruiter=_FakeRecruiter(),  # type: ignore[arg-type]
        )
    )
    assert role.title == "Contract Data Engineer"
    assert not role.in_registry


def test_neither_a_role_nor_a_description_is_refused_with_something_actionable() -> None:
    with pytest.raises(ValidationError) as caught:
        asyncio.run(
            _role_for(
                _FakeSession(),  # type: ignore[arg-type]
                _create_request(),
                recruiter=_FakeRecruiter(),  # type: ignore[arg-type]
            )
        )
    assert "registry" in str(caught.value)


def test_a_pasted_role_needs_more_than_a_title() -> None:
    """Guarding the case the picker makes easy to hit: choosing "paste a
    different one" and typing only a job title."""
    with pytest.raises(ValidationError):
        asyncio.run(
            _role_for(
                _FakeSession(),  # type: ignore[arg-type]
                _create_request(role_title="Data Engineer", job_description="Come join us."),
                recruiter=_FakeRecruiter(),  # type: ignore[arg-type]
            )
        )


def test_a_description_without_a_title_is_refused() -> None:
    with pytest.raises(ValidationError):
        asyncio.run(
            _role_for(
                _FakeSession(),  # type: ignore[arg-type]
                _create_request(job_description=REAL_DESCRIPTION),
                recruiter=_FakeRecruiter(),  # type: ignore[arg-type]
            )
        )


def test_an_unknown_role_id_is_a_not_found_rather_than_a_silent_new_role() -> None:
    with pytest.raises(NotFoundError):
        asyncio.run(
            _role_for(
                _FakeSession(existing=None),  # type: ignore[arg-type]
                _create_request(role_id="does-not-exist"),
                recruiter=_FakeRecruiter(),  # type: ignore[arg-type]
            )
        )


def test_a_registry_role_is_reused_rather_than_copied() -> None:
    existing = Role(
        title="Quality Assurance Engineer",
        family="quality",
        seniority="mid",
        description_text=REAL_DESCRIPTION,
        created_by_id="recruiter-1",
        in_registry=True,
    )
    role = asyncio.run(
        _role_for(
            _FakeSession(existing=existing),  # type: ignore[arg-type]
            _create_request(role_id="posting-1"),
            recruiter=_FakeRecruiter(),  # type: ignore[arg-type]
        )
    )
    assert role is existing
