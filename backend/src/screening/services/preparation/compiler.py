"""Compile a model-authored draft into a validated InterviewBlueprint.

Pure arithmetic and identifier assignment — no I/O, no model calls. Kept
separate from the prompt so that "does the interview fit in 25 minutes" is a
property we test rather than a property we hope for.

Fitting strategy, in order:

1. Convert each question's depth into a nominal duration.
2. If the plan overruns, scale every question down proportionally, but never
   below a floor where a question stops being answerable.
3. If it still overruns, drop questions lowest-priority-last-first until it
   fits, never dropping an ESSENTIAL one.
4. If only essentials remain and they still overrun, keep them and let the
   interview run slightly long. A comparable interview matters more than a
   punctual one.
"""

from __future__ import annotations

from screening.core.errors import PreparationError
from screening.core.logging import get_logger
from screening.domain.time_budget import CLOSING_RESERVE_SECONDS
from screening.schemas.blueprint import (
    CodeSnippet,
    ExpectedSignal,
    FollowUp,
    InterviewBlueprint,
    Priority,
    Question,
    Section,
    SectionKind,
)
from screening.schemas.common import GenerationMetadata, RoleFamily, SeniorityLevel, new_id
from screening.schemas.drafts import BlueprintDraft, Depth, DraftQuestion, InterviewPlan

logger = get_logger(__name__)

# Nominal seconds per question, including the candidate's answer and any
# follow-ups on it. Capped at two minutes: a deep question used to be budgeted
# 260 seconds, and four and a half minutes on one topic is longer than a
# screening call can spend and longer than a candidate wants to be held there.
DEPTH_SECONDS: dict[Depth, int] = {
    Depth.BRIEF: 75,
    Depth.STANDARD: 100,
    Depth.DEEP: 120,
}

# Below this a question cannot be meaningfully answered, so compression stops.
MIN_QUESTION_SECONDS = 60
# Time the personalised introduction occupies before the first question.
INTRODUCTION_SECONDS = 40

# Questions are dropped in this order when the plan will not fit.
_DROP_ORDER: dict[Priority, int] = {
    Priority.OPTIONAL: 0,
    Priority.IMPORTANT: 1,
    Priority.ESSENTIAL: 2,
}


def available_seconds(total_minutes: int) -> int:
    """Time left for questions once the introduction and closing are reserved."""
    return total_minutes * 60 - CLOSING_RESERVE_SECONDS - INTRODUCTION_SECONDS


# The two ends of the conversation, protected from the budget shears. They are
# short and low-priority by nature, so a plain cost-based trim removes them
# first — which is how an interview ends up opening on its hardest technical
# question and never letting the candidate ask anything. Losing a deep dive
# costs some evidence; losing these makes it stop feeling like an interview.
_NEVER_SHED = frozenset({SectionKind.OPENING, SectionKind.CANDIDATE_QUESTIONS})


def trim_plan_to_budget(plan: InterviewPlan, total_minutes: int) -> tuple[InterviewPlan, list[str]]:
    """Drop sections that cannot fit, before paying a writer to fill them.

    The architect routinely plans slightly more than the slot holds. Without
    this, those extra sections get written by a parallel agent and then shed by
    the compiler moments later — real money spent on output nobody ever hears.

    Returns the trimmed plan and the titles of any sections dropped. Never drops
    an ESSENTIAL section, and always keeps at least two so the interview retains
    a shape.
    """
    budget = available_seconds(total_minutes)
    keep = list(plan.sections)
    dropped: list[str] = []

    def cost(index: int) -> int:
        section = keep[index]
        return section.question_count * DEPTH_SECONDS[section.depth]

    while len(keep) > 2 and sum(cost(i) for i in range(len(keep))) > budget:
        sheddable = [
            i
            for i, section in enumerate(keep)
            if section.priority is not Priority.ESSENTIAL and section.kind not in _NEVER_SHED
        ]
        if not sheddable:
            break
        # Lowest priority first and, among equals, the last-planned: the
        # architect front-loads what matters most.
        victim = min(sheddable, key=lambda i: (_DROP_ORDER[keep[i].priority], -i))
        dropped.append(keep[victim].title)
        keep.pop(victim)

    return InterviewPlan(sections=keep), dropped


def _compile_question(
    draft: DraftQuestion, seconds: int, snippets: dict[str, CodeSnippet] | None = None
) -> Question:
    """Assign identifiers, wire follow-ups to signals, substitute real code.

    The snippet is looked up, never taken from the draft. A model that could
    supply the content could also supply content the candidate never wrote, and
    showing someone fabricated code as their own is the one mistake this system
    must be structurally incapable of making.
    """
    signals = [
        ExpectedSignal(id=s.id, description=s.description, keywords=s.keywords)
        for s in draft.expected_signals
    ]
    known_signal_ids = {s.id for s in signals}

    follow_ups: list[FollowUp] = []
    for index, fu in enumerate(draft.follow_ups):
        # A follow-up keyed to a signal the model never defined can never fire,
        # and would fail blueprint validation. Drop it rather than fail the
        # whole preparation run over one dangling reference.
        if fu.trigger.signal_id is not None and fu.trigger.signal_id not in known_signal_ids:
            continue
        follow_ups.append(
            FollowUp(id=new_id("fu"), text=fu.text, trigger=fu.trigger, order=(index + 1) * 10)
        )

    # An unknown id means the writer invented one. Drop the attachment and keep
    # the question: it was written to stand on its own when heard aloud anyway.
    snippet = (snippets or {}).get(draft.snippet_id) if draft.snippet_id else None
    if draft.snippet_id and snippet is None:
        logger.warning("question_referenced_unknown_snippet", snippet_id=draft.snippet_id)

    return Question(
        id=new_id("q"),
        text=draft.text,
        intent=draft.intent,
        competency_ids=draft.competency_ids,
        priority=draft.priority,
        target_seconds=seconds,
        grounding=draft.grounding,
        snippet=snippet,
        expected_signals=signals,
        follow_ups=follow_ups,
        max_follow_ups=min(2, len(follow_ups)) if follow_ups else 0,
    )


def _fit_to_budget(
    drafts: list[tuple[int, DraftQuestion]], available_seconds: int
) -> dict[int, int]:
    """Allocate seconds per question index, dropping what cannot fit.

    Returns a mapping of question index to its allotted seconds; indices absent
    from the mapping were dropped.
    """
    allocation = {i: DEPTH_SECONDS[q.depth] for i, q in drafts}
    keep = dict(allocation)

    total = sum(keep.values())
    if total <= available_seconds:
        return keep

    # Step 2: proportional compression, floored so questions stay answerable.
    scale = available_seconds / total
    for index in keep:
        keep[index] = max(MIN_QUESTION_SECONDS, int(allocation[index] * scale))

    # Step 3: drop from the back, lowest priority first.
    by_priority = sorted(
        (i for i, _ in drafts),
        key=lambda i: (_DROP_ORDER[dict(drafts)[i].priority], -i),
    )
    for index in by_priority:
        if sum(keep.values()) <= available_seconds:
            break
        if dict(drafts)[index].priority is Priority.ESSENTIAL:
            continue
        keep.pop(index, None)

    return keep


def compile_blueprint(
    draft: BlueprintDraft,
    *,
    interview_id: str,
    candidate_name: str,
    role_title: str,
    role_family: RoleFamily,
    target_seniority: SeniorityLevel,
    total_minutes: int,
    generation: GenerationMetadata | None = None,
    snippets: list[CodeSnippet] | None = None,
) -> InterviewBlueprint:
    """Turn a draft into a blueprint that provably fits its slot."""
    by_id = {snippet.id: snippet for snippet in (snippets or [])}
    flat: list[tuple[int, DraftQuestion]] = []
    ownership: list[tuple[int, int]] = []  # (question index, section index)
    for section_index, section in enumerate(draft.sections):
        for question in section.questions:
            flat.append((len(flat), question))
            ownership.append((len(flat) - 1, section_index))

    if not flat:
        raise PreparationError("draft contained no questions")

    available = available_seconds(total_minutes)
    if available < MIN_QUESTION_SECONDS:
        raise PreparationError(f"a {total_minutes}-minute interview leaves no room for questions")

    allocation = _fit_to_budget(flat, available)
    section_of = dict(ownership)

    sections: list[Section] = []
    for section_index, draft_section in enumerate(draft.sections):
        questions = [
            _compile_question(question, allocation[index], by_id)
            for index, question in flat
            if index in allocation and section_of[index] == section_index
        ]
        if not questions:
            # Every question in this section was shed; drop the section rather
            # than emit an empty one, which the contract forbids anyway.
            continue
        sections.append(
            Section(
                id=new_id("sec"),
                kind=draft_section.kind,
                title=draft_section.title,
                transition_in=draft_section.transition_in,
                priority=draft_section.priority,
                questions=questions,
            )
        )

    if not sections:
        raise PreparationError("time budget eliminated every section")

    return InterviewBlueprint(
        interview_id=interview_id,
        role_title=role_title,
        role_family=role_family,
        target_seniority=target_seniority,
        candidate_name=candidate_name,
        total_minutes=total_minutes,
        introduction=draft.introduction,
        interviewer_persona=draft.interviewer_persona,
        sections=sections,
        closing=draft.closing,
        generation=generation,
    )


__all__ = [
    "DEPTH_SECONDS",
    "INTRODUCTION_SECONDS",
    "MIN_QUESTION_SECONDS",
    "available_seconds",
    "compile_blueprint",
    "trim_plan_to_budget",
]
