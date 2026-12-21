"""Coverage and time for a conversational interview.

The scripted conductor decided what the interviewer said, sentence by sentence.
That is what made the interview feel like a form being read at someone: it could
not acknowledge an answer, could not hear "can we skip this", could not answer a
question, and reached for a pre-written follow-up whenever the candidate said
something its author had not anticipated.

So the model now holds the conversation, and this holds it to the brief. It
speaks to nobody. It answers exactly two questions:

    what should be covered next, and how much time is left

Everything the recruiter is promised still comes from here — every prepared
question is handed over exactly once, in order, and the interview ends on time —
while *how* each one is asked, and when it has been answered, belongs to the
interviewer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from screening.schemas.blueprint import InterviewBlueprint, Priority, Question, SectionKind

# Below this the interview is wrapping up: no new topic is handed out, because
# a question asked with ninety seconds left gets a truncated answer that reads
# in the report as weak evidence.
WRAP_UP_SECONDS = 90

# Roughly how long a topic deserves, stated to the interviewer in its
# instructions rather than enforced here. It used to be a hard refusal: told to
# stay when it already had what it needed, the model either stalled or filled
# the time — and once said "we can move on" and then pressed anyway in the same
# breath, which is what a clamp fighting a judgement sounds like out loud.
MIN_TOPIC_SECONDS = 60


@dataclass(frozen=True, slots=True)
class Topic:
    """One prepared question, handed to the interviewer as a brief to cover.

    ``text`` is the question as written and reviewed during preparation. The
    interviewer may ask it in its own words — that is the entire point — but it
    may not open a subject that did not arrive through here.
    """

    question_id: str
    section_id: str
    section_index: int
    section_title: str
    total_sections: int
    text: str
    intent: str
    grounding: str | None
    snippet_id: str | None
    target_seconds: int
    is_candidate_questions: bool


@dataclass(slots=True)
class Supervisor:
    """Hands out prepared topics, in order, once each."""

    blueprint: InterviewBlueprint
    issued: list[str] = field(default_factory=list)
    covered: set[str] = field(default_factory=set)
    _current: Topic | None = None
    _current_started_s: int = 0

    @property
    def current(self) -> Topic | None:
        return self._current

    def total_seconds(self) -> int:
        return self.blueprint.total_minutes * 60

    def remaining_seconds(self, elapsed_s: int) -> int:
        return max(0, self.total_seconds() - elapsed_s)

    def held_seconds(self, elapsed_s: int) -> int:
        return max(0, elapsed_s - self._current_started_s)

    def next_topic(self, elapsed_s: int) -> Topic | None:
        """The next thing to cover, or None when the interview should close.

        Questions are shed rather than rushed when time runs short: an OPTIONAL
        question is skipped if what remains would not let it be answered
        properly, and the candidate's own questions are never shed.
        """
        topic = self.peek(elapsed_s)
        if topic is None:
            self._current = None
            return None
        self.issued.append(topic.question_id)
        self._current = topic
        self._current_started_s = elapsed_s
        return topic

    def peek(self, elapsed_s: int) -> Topic | None:
        """What ``next_topic`` would return, without issuing it."""
        remaining = self.remaining_seconds(elapsed_s)

        for section_index, section in enumerate(self.blueprint.sections):
            for question in section.questions:
                if question.id in self.issued:
                    continue

                is_theirs = section.kind is SectionKind.CANDIDATE_QUESTIONS
                if not is_theirs:
                    if remaining <= WRAP_UP_SECONDS:
                        continue
                    too_tight = remaining < question.target_seconds
                    if question.priority is Priority.OPTIONAL and too_tight:
                        continue

                return _topic_from(
                    question,
                    section_id=section.id,
                    section_index=section_index,
                    section_title=section.title,
                    total_sections=len(self.blueprint.sections),
                    is_candidate_questions=is_theirs,
                )
        return None

    def uncovered_questions(self) -> list[str]:
        return [
            question.id
            for section in self.blueprint.sections
            for question in section.questions
            if question.id not in self.issued
        ]


def _topic_from(
    question: Question,
    *,
    section_id: str,
    section_index: int,
    section_title: str,
    total_sections: int,
    is_candidate_questions: bool,
) -> Topic:
    return Topic(
        question_id=question.id,
        section_id=section_id,
        section_index=section_index,
        section_title=section_title,
        total_sections=total_sections,
        text=question.text,
        intent=question.intent,
        grounding=question.grounding.reference if question.grounding else None,
        snippet_id=question.snippet.id if question.snippet else None,
        target_seconds=question.target_seconds,
        is_candidate_questions=is_candidate_questions,
    )


__all__ = ["MIN_TOPIC_SECONDS", "WRAP_UP_SECONDS", "Supervisor", "Topic"]
