"""Trimming happens before the section writers run, so it saves real money."""

from __future__ import annotations

from screening.schemas.blueprint import Priority, SectionKind
from screening.schemas.drafts import Depth, InterviewPlan, PlannedSection
from screening.services.preparation.compiler import available_seconds, trim_plan_to_budget


def planned(
    title: str,
    *,
    priority: Priority = Priority.IMPORTANT,
    questions: int = 3,
    depth: Depth = Depth.DEEP,
) -> PlannedSection:
    return PlannedSection(
        kind=SectionKind.EXPERIENCE_DEEP_DIVE,
        title=title,
        priority=priority,
        focus="Probe the billing migration at Acme in depth.",
        competency_ids=["system_design"],
        question_count=questions,
        depth=depth,
    )


def ends() -> tuple[PlannedSection, PlannedSection]:
    """The opening and closing sections every plan must carry.

    Both are short, and the trimmer is forbidden from shedding either: an
    interview that opens on its hardest question and never lets the candidate
    ask anything is not a screening call.
    """
    return (
        PlannedSection(
            kind=SectionKind.OPENING,
            title="Warm-up",
            priority=Priority.IMPORTANT,
            focus="Settle them in.",
            competency_ids=["system_design"],
            question_count=1,
            depth=Depth.BRIEF,
        ),
        PlannedSection(
            kind=SectionKind.CANDIDATE_QUESTIONS,
            title="Their questions",
            priority=Priority.IMPORTANT,
            focus="Invite their questions.",
            competency_ids=["system_design"],
            question_count=1,
            depth=Depth.BRIEF,
        ),
    )


def plan_of(*middle: PlannedSection) -> InterviewPlan:
    opening, closing = ends()
    return InterviewPlan(sections=[opening, *middle, closing])


def cost_of(plan: InterviewPlan) -> int:
    from screening.services.preparation.compiler import DEPTH_SECONDS

    return sum(s.question_count * DEPTH_SECONDS[s.depth] for s in plan.sections)


def test_a_plan_that_already_fits_is_left_alone() -> None:
    plan = plan_of(planned("One", questions=2, depth=Depth.STANDARD), planned("Two", questions=2))
    trimmed, dropped = trim_plan_to_budget(plan, 30)

    assert dropped == []
    assert len(trimmed.sections) == 4


def test_an_overlong_plan_is_trimmed_to_fit() -> None:
    plan = plan_of(*(planned(f"Section {i}", questions=4, depth=Depth.DEEP) for i in range(4)))
    trimmed, dropped = trim_plan_to_budget(plan, 20)

    assert dropped
    assert cost_of(trimmed) <= available_seconds(20)


def test_trimming_stops_at_the_floor_even_if_it_still_overruns() -> None:
    """The two-section floor wins; per-question shedding finishes the job.

    Trimming exists to avoid paying writers for discarded sections, not to
    guarantee a fit — the compiler still sheds individual questions afterwards.
    """
    plan = plan_of(
        *(
            planned(f"Section {i}", priority=Priority.OPTIONAL, questions=5, depth=Depth.DEEP)
            for i in range(4)
        )
    )
    trimmed, dropped = trim_plan_to_budget(plan, 20)

    # Shedding never goes below two sections, and never takes either end: what
    # goes is the middle, however far over budget the plan still is.
    assert dropped
    assert len(trimmed.sections) >= 2
    kinds = {s.kind for s in trimmed.sections}
    assert SectionKind.OPENING in kinds
    assert SectionKind.CANDIDATE_QUESTIONS in kinds


def test_optional_sections_are_dropped_before_important_ones() -> None:
    plan = plan_of(
        planned("Keep me", priority=Priority.ESSENTIAL),
        planned("Important", priority=Priority.IMPORTANT),
        planned("Optional", priority=Priority.OPTIONAL),
    )
    _, dropped = trim_plan_to_budget(plan, 15)

    assert "Optional" in dropped
    assert "Keep me" not in dropped


def test_essential_sections_are_never_dropped() -> None:
    plan = plan_of(*(planned(f"Essential {i}", priority=Priority.ESSENTIAL) for i in range(3)))
    trimmed, dropped = trim_plan_to_budget(plan, 15)

    assert dropped == []
    assert len(trimmed.sections) == 5


def test_at_least_two_sections_always_survive() -> None:
    plan = plan_of(
        *(planned(f"Section {i}", priority=Priority.OPTIONAL, questions=5) for i in range(4))
    )
    trimmed, _ = trim_plan_to_budget(plan, 15)

    assert len(trimmed.sections) >= 2
