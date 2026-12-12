"""The compiler must guarantee what the prompt cannot: the interview fits."""

from __future__ import annotations

import pytest

from screening.core.errors import PreparationError
from screening.schemas.blueprint import (
    FollowUpTrigger,
    InterviewBlueprint,
    Priority,
    SectionKind,
    TriggerKind,
)
from screening.schemas.common import RoleFamily, SeniorityLevel
from screening.schemas.drafts import (
    BlueprintDraft,
    Depth,
    DraftFollowUp,
    DraftQuestion,
    DraftSection,
    DraftSignal,
)
from screening.services.preparation.compiler import MIN_QUESTION_SECONDS, compile_blueprint


def compile_for(draft: BlueprintDraft, minutes: int) -> InterviewBlueprint:
    return compile_blueprint(
        draft,
        interview_id="int_1",
        candidate_name="Priya Nair",
        role_title="Senior Backend Engineer",
        role_family=RoleFamily.ENGINEERING,
        target_seniority=SeniorityLevel.SENIOR,
        total_minutes=minutes,
    )


def draft_question(
    *, priority: Priority = Priority.IMPORTANT, depth: Depth = Depth.STANDARD
) -> DraftQuestion:
    return DraftQuestion(
        text="What made you rule out a hard cutover for the billing migration?",
        intent="Probe the reasoning behind a stated architectural decision.",
        competency_ids=["system_design"],
        priority=priority,
        depth=depth,
        expected_signals=[
            DraftSignal(id="rollback", description="rollback plan", keywords=["rollback", "revert"])
        ],
        follow_ups=[
            DraftFollowUp(
                text="How would you have rolled that back?",
                trigger=FollowUpTrigger(kind=TriggerKind.MISSING_SIGNAL, signal_id="rollback"),
            )
        ],
    )


def make_draft(sections: list[DraftSection]) -> BlueprintDraft:
    # A real draft always has at least two sections; pad so individual tests can
    # focus on the one section they care about.
    if len(sections) < 2:
        sections = [*sections, section([draft_question(depth=Depth.BRIEF)], title="Wrap up")]
    return BlueprintDraft(
        introduction=(
            "Hi Priya, thanks for the time. I've read through your background, including "
            "the billing migration at Acme, so let's go straight into the decisions behind it."
        ),
        interviewer_persona=(
            "You are a warm, experienced interviewer. One question at a time. Never ask "
            "the candidate to introduce themselves."
        ),
        sections=sections,
        closing="That's everything from me — the team will follow up within a week.",
    )


def section(questions: list[DraftQuestion], *, title: str = "Deep dive") -> DraftSection:
    return DraftSection(
        kind=SectionKind.EXPERIENCE_DEEP_DIVE,
        title=title,
        transition_in="I'd like to start with the billing migration.",
        questions=questions,
    )


class TestFitting:
    def test_a_reasonable_draft_compiles_unchanged(self) -> None:
        draft = make_draft(
            [
                section([draft_question() for _ in range(3)], title="Experience"),
                section([draft_question()], title="Design"),
            ]
        )
        blueprint = compile_for(draft, 25)

        assert sum(len(s.questions) for s in blueprint.sections) == 4
        assert blueprint.candidate_name == "Priya Nair"

    @pytest.mark.parametrize("minutes", [15, 20, 25, 30])
    def test_an_overlong_draft_always_fits_its_slot(self, minutes: int) -> None:
        """The contract rejects overruns, so the compiler must never produce one."""
        draft = make_draft(
            [
                section([draft_question(depth=Depth.DEEP) for _ in range(8)], title="Part one"),
                section([draft_question(depth=Depth.DEEP) for _ in range(8)], title="Part two"),
            ]
        )
        blueprint = compile_for(draft, minutes)

        planned = sum(q.target_seconds for s in blueprint.sections for q in s.questions)
        assert planned <= minutes * 60
        assert all(
            q.target_seconds >= MIN_QUESTION_SECONDS
            for s in blueprint.sections
            for q in s.questions
        )

    def test_essential_questions_survive_an_aggressive_squeeze(self) -> None:
        draft = make_draft(
            [
                section(
                    [
                        draft_question(priority=Priority.ESSENTIAL, depth=Depth.DEEP),
                        *[
                            draft_question(priority=Priority.OPTIONAL, depth=Depth.DEEP)
                            for _ in range(7)
                        ],
                    ],
                    title="Squeeze",
                ),
                section(
                    [
                        draft_question(priority=Priority.OPTIONAL, depth=Depth.DEEP)
                        for _ in range(8)
                    ],
                    title="More squeeze",
                ),
            ]
        )
        blueprint = compile_for(draft, 15)

        essentials = [
            q for s in blueprint.sections for q in s.questions if q.priority is Priority.ESSENTIAL
        ]
        assert len(essentials) == 1

    def test_a_draft_with_no_room_at_all_is_refused(self) -> None:
        draft = make_draft([section([draft_question()])])
        with pytest.raises(PreparationError, match="no room"):
            # Below the contract's own floor, but the compiler must not produce
            # a nonsense blueprint if a caller ever gets here.
            compile_for(draft, 2)


class TestIdentityAndWiring:
    def test_ids_are_assigned_and_unique(self) -> None:
        draft = make_draft([section([draft_question() for _ in range(4)])])
        blueprint = compile_for(draft, 25)

        ids = [q.id for s in blueprint.sections for q in s.questions]
        assert len(ids) == len(set(ids))
        assert all(qid.startswith("q_") for qid in ids)

    def test_follow_ups_keep_their_signal_wiring(self) -> None:
        draft = make_draft([section([draft_question()])])
        blueprint = compile_for(draft, 25)

        question = blueprint.sections[0].questions[0]
        assert question.follow_ups[0].trigger.signal_id == "rollback"
        assert {s.id for s in question.expected_signals} == {"rollback"}

    def test_a_follow_up_referencing_a_missing_signal_is_dropped(self) -> None:
        """A dangling reference should cost one follow-up, not the whole run."""
        question = draft_question()
        question.follow_ups.append(
            DraftFollowUp(
                text="What about load testing?",
                trigger=FollowUpTrigger(kind=TriggerKind.MISSING_SIGNAL, signal_id="load_testing"),
            )
        )
        blueprint = compile_for(make_draft([section([question])]), 25)

        compiled = blueprint.sections[0].questions[0]
        assert len(compiled.follow_ups) == 1
        assert compiled.follow_ups[0].trigger.signal_id == "rollback"
