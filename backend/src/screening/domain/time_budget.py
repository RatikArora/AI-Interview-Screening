"""Time budgeting: deciding what still fits.

A generated interview almost always wants to be longer than its slot. Rather
than letting it overrun or truncating arbitrarily at the end, the machine
consults this module before every question and sheds low-priority content early,
while there is still time to spend on what matters.

The invariant that keeps interviews comparable across candidates: an ESSENTIAL
question is never shed for time. If the schedule cannot fit them, the interview
runs slightly long rather than skipping something the report depends on.
"""

from __future__ import annotations

from dataclasses import dataclass

from screening.schemas.blueprint import InterviewBlueprint, Priority, Question

# Seconds held back for the closing statement and the candidate's own questions.
CLOSING_RESERVE_SECONDS = 90
# How long we assume a follow-up takes when projecting the remaining schedule.
FOLLOW_UP_ESTIMATE_SECONDS = 45
# Slack above the strict requirement before the interview counts as running late.
LATE_BUFFER_SECONDS = 60

# Seconds a candidate needs per line of unfamiliar code on screen. Code is read
# far slower than prose, and this is their own code seen cold, months later.
SECONDS_PER_SNIPPET_LINE = 2.5
# However long the file, silence past this is not reading any more.
MAX_READING_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class Cursor:
    """A position in the flattened question sequence."""

    section_index: int
    question_index: int

    def as_tuple(self) -> tuple[int, int]:
        return (self.section_index, self.question_index)


@dataclass(frozen=True, slots=True)
class ScheduledQuestion:
    cursor: Cursor
    question: Question
    section_id: str
    # True when the cursor moved into a new section and its transition line
    # should be spoken first.
    enters_new_section: bool


def iter_questions(
    blueprint: InterviewBlueprint, start: Cursor | None = None
) -> list[tuple[Cursor, Question]]:
    """Flatten the blueprint into an ordered question sequence from ``start``."""
    begin = start or Cursor(0, 0)
    out: list[tuple[Cursor, Question]] = []
    for s_idx, section in enumerate(blueprint.sections):
        if s_idx < begin.section_index:
            continue
        first_q = begin.question_index if s_idx == begin.section_index else 0
        for q_idx in range(first_q, len(section.questions)):
            out.append((Cursor(s_idx, q_idx), section.questions[q_idx]))
    return out


def essential_seconds_after(blueprint: InterviewBlueprint, cursor: Cursor) -> int:
    """Total time owed to ESSENTIAL questions strictly after ``cursor``."""
    return sum(
        q.target_seconds
        for c, q in iter_questions(blueprint, cursor)
        if c.as_tuple() > cursor.as_tuple() and q.priority is Priority.ESSENTIAL
    )


def next_scheduled_question(
    blueprint: InterviewBlueprint,
    cursor: Cursor,
    remaining_seconds: int,
    *,
    skipped_section_ids: frozenset[str] = frozenset(),
) -> tuple[ScheduledQuestion | None, list[str]]:
    """Find the next question that should actually be asked.

    Returns the question to ask (or None when the interview should move to its
    closing) along with the ids of any questions shed for time, so the caller
    can record them as events. Shedding is visible in the report: a competency
    that went unasked must not read as a competency the candidate failed.
    """
    shed: list[str] = []
    current_section = cursor.section_index

    for candidate_cursor, question in iter_questions(blueprint, cursor):
        section = blueprint.sections[candidate_cursor.section_index]

        if section.id in skipped_section_ids:
            shed.append(question.id)
            continue

        if question.priority is not Priority.ESSENTIAL:
            reserved = (
                essential_seconds_after(blueprint, candidate_cursor) + CLOSING_RESERVE_SECONDS
            )
            if remaining_seconds < question.target_seconds + reserved:
                shed.append(question.id)
                continue

        return (
            ScheduledQuestion(
                cursor=candidate_cursor,
                question=question,
                section_id=section.id,
                enters_new_section=candidate_cursor.section_index != current_section
                or candidate_cursor.question_index == 0,
            ),
            shed,
        )

    return None, shed


def silence_allowance_seconds(question: Question | None, base_seconds: float) -> float:
    """How long silence may last before it counts as a non-answer.

    The watchdog starts when the interviewer stops speaking — which, for a
    question carrying code, is the exact moment the candidate starts reading.
    The base allowance is a think-pause; without widening it, someone would be
    prompted to elaborate around the fourth line of a file they have not
    finished opening.
    """
    if question is None or question.snippet is None:
        return base_seconds
    reading = min(question.snippet.line_count * SECONDS_PER_SNIPPET_LINE, MAX_READING_SECONDS)
    return base_seconds + reading


def question_at(blueprint: InterviewBlueprint, cursor: Cursor) -> Question | None:
    if cursor.section_index >= len(blueprint.sections):
        return None
    questions = blueprint.sections[cursor.section_index].questions
    if cursor.question_index >= len(questions):
        return None
    return questions[cursor.question_index]


def required_seconds_from(blueprint: InterviewBlueprint, cursor: Cursor) -> int:
    """Time still owed: the question at the cursor, later essentials, the close."""
    current = question_at(blueprint, cursor)
    return (
        (current.target_seconds if current else 0)
        + essential_seconds_after(blueprint, cursor)
        + CLOSING_RESERVE_SECONDS
    )


def has_time_for_follow_up(
    blueprint: InterviewBlueprint, cursor: Cursor, remaining_seconds: int
) -> bool:
    """Whether a follow-up fits without eating into essential content."""
    reserved = essential_seconds_after(blueprint, cursor) + CLOSING_RESERVE_SECONDS
    return remaining_seconds >= FOLLOW_UP_ESTIMATE_SECONDS + reserved


def is_running_late(blueprint: InterviewBlueprint, cursor: Cursor, remaining_seconds: int) -> bool:
    """True when the remaining time barely covers what still has to be asked.

    Counts the question about to be asked, not just the ones after it — the
    earlier version excluded it and so never fired on the final question.
    """
    return remaining_seconds <= required_seconds_from(blueprint, cursor) + LATE_BUFFER_SECONDS


__all__ = [
    "CLOSING_RESERVE_SECONDS",
    "FOLLOW_UP_ESTIMATE_SECONDS",
    "LATE_BUFFER_SECONDS",
    "MAX_READING_SECONDS",
    "SECONDS_PER_SNIPPET_LINE",
    "Cursor",
    "ScheduledQuestion",
    "essential_seconds_after",
    "has_time_for_follow_up",
    "is_running_late",
    "iter_questions",
    "next_scheduled_question",
    "question_at",
    "required_seconds_from",
    "silence_allowance_seconds",
]
