"""Reusing a registry role's competencies instead of re-deriving them.

The saving in money is small. The reason this matters is fairness: every
interview used to re-derive competencies from the same unchanged job
description, so two candidates for one opening could be measured against two
independently-worded structures. A registry role now yields one structure that
every applicant to it is judged against.
"""

from __future__ import annotations

import asyncio

import pytest

from screening.core.errors import LLMError
from screening.llm.base import CostBudget
from screening.schemas.common import RoleFamily, SeniorityLevel
from screening.schemas.profile import Competency, RoleSpec
from screening.services.preparation import pipeline
from screening.services.preparation.pipeline import PreparationInput, _role_spec_for

ON_FILE = RoleSpec(
    title="Quality Assurance Engineer",
    role_family=RoleFamily.QUALITY,
    target_seniority=SeniorityLevel.MID,
    mission="Keep releases safe to ship.",
    competencies=[
        Competency(id="test_strategy", name="Test strategy", description="Chooses coverage."),
        Competency(id="release_judgement", name="Release judgement", description="Calls it."),
    ],
)

JOB_DESCRIPTION = "Own regression testing for each release. " * 12


def _request(known: RoleSpec | None) -> PreparationInput:
    return PreparationInput(
        interview_id="interview-1",
        resume_text="A résumé.",
        job_description=JOB_DESCRIPTION,
        role_title="Quality Assurance Engineer",
        known_role_spec=known,
    )


def _budget() -> CostBudget:
    return CostBudget(limit_usd=1.0, purpose="test")


def test_a_known_spec_is_returned_untouched() -> None:
    spec, _ = asyncio.run(_role_spec_for(_request(ON_FILE), JOB_DESCRIPTION, budget=_budget()))
    assert spec is ON_FILE
    assert [c.id for c in spec.competencies] == ["test_strategy", "release_judgement"]


def test_a_known_spec_costs_nothing() -> None:
    """No call was made, so no call may appear on the ledger. A zero-cost row
    would misreport what this interview actually did."""
    budget = _budget()
    _, record = asyncio.run(_role_spec_for(_request(ON_FILE), JOB_DESCRIPTION, budget=budget))
    assert record is None
    assert budget.spent_usd == 0.0
    assert budget.calls == 0
    assert budget.records == []


def test_two_candidates_for_one_role_get_the_same_competencies() -> None:
    """The fairness property, stated as a test: identical structure, not merely
    a similar one."""
    first, _ = asyncio.run(_role_spec_for(_request(ON_FILE), JOB_DESCRIPTION, budget=_budget()))
    second, _ = asyncio.run(_role_spec_for(_request(ON_FILE), JOB_DESCRIPTION, budget=_budget()))
    assert [c.id for c in first.competencies] == [c.id for c in second.competencies]
    assert first.mission == second.mission


def test_without_a_known_spec_the_role_is_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The other branch still runs — reuse must not silently swallow the case
    where there is nothing on file."""
    called: list[str] = []

    async def _fake_extract_role(job_description: str, **kwargs: object) -> tuple[RoleSpec, object]:
        called.append(job_description)
        raise LLMError("would have called the model")

    monkeypatch.setattr(pipeline, "extract_role", _fake_extract_role)
    with pytest.raises(LLMError):
        asyncio.run(_role_spec_for(_request(None), JOB_DESCRIPTION, budget=_budget()))
    assert called == [JOB_DESCRIPTION]
