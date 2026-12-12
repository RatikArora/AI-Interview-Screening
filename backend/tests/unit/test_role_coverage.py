"""Every role family produces an interview that asks for the right thing.

The platform is sold as role-agnostic, so the failure this guards is quiet: an
unmapped family silently gets the engineering rubric, and a QA engineer spends
fifteen minutes being asked what they built instead of what they caught.
"""

from __future__ import annotations

import pytest

from screening.llm.prompts.preparation import (
    EVIDENCE_BY_FAMILY,
    GENERIC_EVIDENCE,
    LEADS_PEOPLE,
    evidence_for,
)
from screening.schemas.common import RoleFamily, SeniorityLevel


def test_every_family_except_other_has_its_own_rubric() -> None:
    """`other` is the deliberate fallback; anything else missing is a gap."""
    missing = {
        family.value
        for family in RoleFamily
        if family is not RoleFamily.OTHER and family.value not in EVIDENCE_BY_FAMILY
    }
    assert not missing, f"families with no evidence rubric: {sorted(missing)}"


@pytest.mark.parametrize("family", list(RoleFamily))
def test_no_family_ever_yields_an_empty_brief(family: RoleFamily) -> None:
    brief = evidence_for(family.value, SeniorityLevel.MID.value)
    assert len(brief) > 40, family


def test_an_unknown_family_still_gets_a_usable_brief() -> None:
    """A role nobody anticipated must still be interviewed properly."""
    brief = evidence_for("astrophysics", SeniorityLevel.SENIOR.value)
    assert brief == GENERIC_EVIDENCE
    assert "job description" in brief


def test_quality_asks_what_they_caught_not_what_they_built() -> None:
    brief = evidence_for(RoleFamily.QUALITY.value, SeniorityLevel.MID.value)
    assert "caught" in brief
    assert brief != EVIDENCE_BY_FAMILY["engineering"]


@pytest.mark.parametrize("seniority", sorted(LEADS_PEOPLE))
@pytest.mark.parametrize("family", [RoleFamily.ENGINEERING, RoleFamily.SALES, RoleFamily.OTHER])
def test_people_leaders_are_asked_about_decisions_not_craft(
    family: RoleFamily, seniority: str
) -> None:
    """Orthogonal to family: a sales director and an engineering director are
    more alike at interview than a sales director and an account executive."""
    brief = evidence_for(family.value, seniority)
    assert "other people's work" in brief
    assert brief != EVIDENCE_BY_FAMILY.get(family.value, GENERIC_EVIDENCE)


def test_a_senior_individual_contributor_is_not_treated_as_a_manager() -> None:
    """Staff and lead carry scope, not reports."""
    for seniority in (SeniorityLevel.STAFF, SeniorityLevel.LEAD, SeniorityLevel.SENIOR):
        brief = evidence_for(RoleFamily.ENGINEERING.value, seniority.value)
        assert brief == EVIDENCE_BY_FAMILY["engineering"], seniority


def test_a_leader_is_still_expected_to_know_the_craft() -> None:
    """The domain rubric is carried inside the leadership brief, not dropped."""
    brief = evidence_for(RoleFamily.CUSTOMER_SUCCESS.value, SeniorityLevel.DIRECTOR.value)
    assert EVIDENCE_BY_FAMILY["customer_success"] in brief


def test_seniority_is_optional_and_defaults_to_the_craft_rubric() -> None:
    assert evidence_for(RoleFamily.DESIGN.value) == EVIDENCE_BY_FAMILY["design"]
