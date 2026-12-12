"""Builders for test fixtures.

Kept deliberately explicit rather than randomised: a failing state-machine test
should point at one obvious blueprint, not send you hunting through a seed.
"""

from __future__ import annotations

from screening.schemas.blueprint import (
    ExpectedSignal,
    FollowUp,
    FollowUpTrigger,
    Grounding,
    InterviewBlueprint,
    Priority,
    Question,
    Section,
    SectionKind,
    TriggerKind,
)
from screening.schemas.common import RoleFamily, SeniorityLevel


def make_question(
    *,
    qid: str,
    text: str = "Walk me through how you approached that.",
    priority: Priority = Priority.IMPORTANT,
    target_seconds: int = 150,
    signals: list[tuple[str, list[str]]] | None = None,
    follow_ups: list[FollowUp] | None = None,
    max_follow_ups: int = 2,
) -> Question:
    return Question(
        id=qid,
        text=text,
        intent="Establish depth of ownership on a claimed project.",
        competency_ids=["system_design"],
        priority=priority,
        target_seconds=target_seconds,
        grounding=Grounding(
            source="resume",
            reference="Acme — Senior Engineer, 2021-2023",
            detail="Led migration of the billing service",
        ),
        expected_signals=[
            ExpectedSignal(id=sid, description=f"mentions {sid}", keywords=kw)
            for sid, kw in (signals or [])
        ],
        follow_ups=follow_ups or [],
        max_follow_ups=max_follow_ups,
    )


def missing_signal_follow_up(signal_id: str, *, order: int = 10) -> FollowUp:
    return FollowUp(
        id=f"fu_{signal_id}",
        text=f"What about {signal_id}? How did you handle that?",
        trigger=FollowUpTrigger(kind=TriggerKind.MISSING_SIGNAL, signal_id=signal_id),
        order=order,
    )


def short_answer_follow_up(min_words: int = 30, *, order: int = 50) -> FollowUp:
    return FollowUp(
        id="fu_short",
        text="Could you take me through that in a bit more detail?",
        trigger=FollowUpTrigger(kind=TriggerKind.TOO_SHORT, min_words=min_words),
        order=order,
    )


def make_blueprint(
    *,
    sections: list[Section] | None = None,
    total_minutes: int = 25,
    interview_id: str = "int_test",
) -> InterviewBlueprint:
    if sections is None:
        sections = [
            Section(
                id="sec_experience",
                kind=SectionKind.EXPERIENCE_DEEP_DIVE,
                title="Billing migration",
                transition_in="I'd like to start with the billing migration at Acme.",
                priority=Priority.ESSENTIAL,
                questions=[
                    make_question(
                        qid="q1",
                        priority=Priority.ESSENTIAL,
                        signals=[("rollback", ["rollback", "roll back", "revert"])],
                        follow_ups=[missing_signal_follow_up("rollback")],
                    ),
                    make_question(qid="q2", priority=Priority.OPTIONAL),
                ],
            ),
            Section(
                id="sec_competency",
                kind=SectionKind.COMPETENCY_PROBE,
                title="System design",
                transition_in="Let's shift to how you think about design trade-offs.",
                priority=Priority.IMPORTANT,
                questions=[make_question(qid="q3", priority=Priority.ESSENTIAL)],
            ),
        ]

    return InterviewBlueprint(
        interview_id=interview_id,
        id="bp_test",
        role_title="Senior Backend Engineer",
        role_family=RoleFamily.ENGINEERING,
        target_seniority=SeniorityLevel.SENIOR,
        candidate_name="Priya Nair",
        total_minutes=total_minutes,
        introduction=(
            "Hi Priya, thanks for making the time. I've read through your background — "
            "particularly the billing migration at Acme — so rather than covering ground "
            "you've already written down, I'd like to dig into the decisions behind it."
        ),
        interviewer_persona=(
            "You are an experienced, warm technical interviewer. You never ask the "
            "candidate to introduce themselves. You ask one question at a time and let "
            "silence do its work."
        ),
        sections=sections,
        closing="That's everything from me. The team will be in touch within a week.",
    )
