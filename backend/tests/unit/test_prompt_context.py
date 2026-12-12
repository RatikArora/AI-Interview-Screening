"""The cheap rendering must still carry every specific.

These renderings exist to stop paying for JSON punctuation five times per
interview, but the saving is only worth having if nothing a question could be
grounded in goes missing on the way. So: every organisation, date, claim,
technology and competency id in the fixture has to survive, and the output
still has to be materially smaller than the dump it replaced.
"""

from __future__ import annotations

from screening.llm.prompts.context import render_competency, render_profile, render_role
from screening.schemas.common import RoleFamily, SeniorityLevel
from screening.schemas.profile import (
    CandidateProfile,
    Competency,
    Education,
    Experience,
    Project,
    RequirementImportance,
    RoleSpec,
    Skill,
)

PROFILE = CandidateProfile(
    full_name="Priya Nair",
    headline="Backend engineer, payments and billing",
    total_experience_years=8.5,
    inferred_seniority=SeniorityLevel.SENIOR,
    experiences=[
        Experience(
            organisation="Acme Payments",
            title="Senior Backend Engineer",
            start="2021-03",
            end="2024-08",
            duration_months=41,
            summary="Owned the billing platform through a move off the monolith.",
            technologies=["Python", "PostgreSQL", "Kafka"],
            claims=[
                "Cut month-end invoice generation from 6 hours to 20 minutes",
                "Ran a dual-write cutover with no billing downtime",
            ],
        ),
        Experience(
            organisation="Northwind Logistics",
            title="Backend Engineer",
            start="2018-01",
            end="2021-02",
            summary="Built the route planning service and its dispatch API.",
            technologies=["Go", "Redis"],
            claims=["Reduced dispatch latency by 40%"],
        ),
    ],
    projects=[
        Project(
            name="ledger-tools",
            description="Reconciliation helpers for double-entry ledgers.",
            role_of_candidate="sole author",
            technologies=["Rust"],
            url="https://github.com/priyanair/ledger-tools",
            verified_from_source=True,
        )
    ],
    skills=[
        Skill(name="Python", years=8),
        Skill(name="PostgreSQL", years=6),
        Skill(name="Distributed systems"),
    ],
    education=[Education(institution="NIT Trichy", qualification="B.Tech")],
    standout_signals=["Ran a billing cutover with no downtime"],
    gaps_and_ambiguities=["'Improved performance significantly' is never quantified"],
)

ROLE = RoleSpec(
    title="Staff Backend Engineer",
    role_family=RoleFamily.ENGINEERING,
    target_seniority=SeniorityLevel.STAFF,
    mission="Own the payments platform end to end.",
    competencies=[
        Competency(
            id="system_design",
            name="System Design",
            description="Designs systems that survive contact with production.",
            signals_of_strength=["Names the trade-off they accepted"],
            signals_of_weakness=["Describes only the happy path"],
        ),
        Competency(
            id="operational_ownership",
            name="Operational Ownership",
            description="Runs what they build.",
            importance=RequirementImportance.STRONG_PLUS,
        ),
    ],
    domain_context=["Payments in India, UPI-first"],
)

MINIMAL = CandidateProfile(
    full_name="Sam Doe",
    total_experience_years=2,
    inferred_seniority=SeniorityLevel.JUNIOR,
    experiences=[
        Experience(organisation="Solo", title="Contractor", summary="Built internal tools.")
    ],
)


# --- nothing groundable goes missing ----------------------------------------


def test_every_organisation_and_date_survives() -> None:
    rendered = render_profile(PROFILE)

    for experience in PROFILE.experiences:
        assert experience.organisation in rendered
        assert experience.title in rendered
        assert experience.summary in rendered
        assert experience.start is not None
        assert experience.start in rendered


def test_every_claim_survives() -> None:
    rendered = render_profile(PROFILE)

    for experience in PROFILE.experiences:
        for claim in experience.claims:
            assert claim in rendered


def test_every_technology_survives() -> None:
    rendered = render_profile(PROFILE)

    technologies = {tech for e in PROFILE.experiences for tech in e.technologies}
    technologies |= {tech for p in PROFILE.projects for tech in p.technologies}
    assert technologies
    for tech in technologies:
        assert tech in rendered


def test_projects_signals_and_gaps_survive() -> None:
    rendered = render_profile(PROFILE)

    assert "ledger-tools" in rendered
    assert "https://github.com/priyanair/ledger-tools" in rendered
    assert PROFILE.standout_signals[0] in rendered
    assert PROFILE.gaps_and_ambiguities[0] in rendered


def test_every_competency_id_survives_in_the_role() -> None:
    rendered = render_role(ROLE)

    assert ROLE.mission in rendered
    for competency in ROLE.competencies:
        assert competency.id in rendered
        assert competency.name in rendered
        assert competency.description in rendered


def test_a_competency_carries_its_signals() -> None:
    rendered = render_competency(ROLE.competencies[0])

    assert "system_design" in rendered
    assert "Names the trade-off they accepted" in rendered
    assert "Describes only the happy path" in rendered
    # An unspecified list still has to say so, or the assessor invents one.
    assert "(unspecified)" in render_competency(ROLE.competencies[1])


# --- what is deliberately withheld ------------------------------------------


def test_the_introduction_never_sees_the_gaps_list() -> None:
    """Spoken at a candidate, "your claim is vague" would be indefensible."""
    background = render_profile(PROFILE, background_only=True)

    assert PROFILE.gaps_and_ambiguities[0] not in background
    assert "Acme Payments" in background
    assert PROFILE.standout_signals[0] in background


# --- empty sections are omitted, not stubbed --------------------------------


def test_empty_sections_are_dropped_entirely() -> None:
    rendered = render_profile(MINIMAL)

    assert "PROJECTS" not in rendered
    assert "SKILLS" not in rendered
    assert "WORTH ASKING ABOUT" not in rendered
    assert "VAGUE OR UNEXPLAINED" not in rendered
    assert "Solo — Contractor" in rendered


def test_a_role_without_domain_context_omits_the_heading() -> None:
    rendered = render_role(ROLE.model_copy(update={"domain_context": []}))

    assert "CONTEXT THE INTERVIEWER MAY REFERENCE" not in rendered
    assert "COMPETENCIES" in rendered


# --- the point of the exercise ----------------------------------------------


def test_the_rendering_is_materially_smaller_than_the_json_dump() -> None:
    dumped = PROFILE.model_dump_json(indent=2, exclude_none=True)
    rendered = render_profile(PROFILE)

    assert len(rendered) < len(dumped) * 0.6, f"{len(rendered)} vs {len(dumped)}"


def test_the_role_rendering_is_materially_smaller_too() -> None:
    dumped = ROLE.model_dump_json(indent=2, exclude_none=True)
    rendered = render_role(ROLE)

    assert len(rendered) < len(dumped) * 0.6, f"{len(rendered)} vs {len(dumped)}"
