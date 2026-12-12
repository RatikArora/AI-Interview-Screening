"""The Interview Blueprint: a fully pre-computed interview.

This is the contract between the slow preparation pipeline and the latency-
critical live interview. Everything expensive — deciding what to ask, in what
order, how to phrase it, what a good answer contains, and which follow-up to
reach for — is resolved here, minutes before the candidate joins.

The single hard rule that makes sub-second turns possible: during the live
interview, choosing the next thing to say must never require a model call.
Follow-up triggers are therefore *declarative and mechanically evaluable*
(keyword coverage, answer length, explicit uncertainty) rather than "ask the
LLM whether that was a good answer".
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from screening.schemas.common import (
    BLUEPRINT_SCHEMA_VERSION,
    GenerationMetadata,
    RoleFamily,
    SeniorityLevel,
    StrictModel,
    new_id,
)


class SectionKind(StrEnum):
    OPENING = "opening"
    EXPERIENCE_DEEP_DIVE = "experience_deep_dive"
    COMPETENCY_PROBE = "competency_probe"
    ROLE_SPECIFIC = "role_specific"
    BEHAVIOURAL = "behavioural"
    CANDIDATE_QUESTIONS = "candidate_questions"
    CLOSING = "closing"


class Priority(StrEnum):
    """Drop order when the interview runs behind schedule.

    The time budgeter sheds OPTIONAL first and never sheds ESSENTIAL, which is
    what keeps a rushed interview still comparable to an unrushed one.
    """

    ESSENTIAL = "essential"
    IMPORTANT = "important"
    OPTIONAL = "optional"


class TriggerKind(StrEnum):
    """Conditions evaluable in microseconds against the answer transcript."""

    # A concept the question was designed to elicit went unmentioned.
    MISSING_SIGNAL = "missing_signal"
    # Answer was too short to contain substance.
    TOO_SHORT = "too_short"
    # Candidate described a team's work without locating their own contribution.
    NO_PERSONAL_OWNERSHIP = "no_personal_ownership"
    # Claims made without any quantities, comparisons, or concrete detail.
    NO_SPECIFICS = "no_specifics"
    # Candidate signalled they did not know or misunderstood.
    EXPRESSED_UNCERTAINTY = "expressed_uncertainty"
    # Always ask once if time allows — a planned second layer, not a repair.
    ALWAYS = "always"


class FollowUpTrigger(StrictModel):
    kind: TriggerKind
    # Required for MISSING_SIGNAL: which expected_signal id went unaddressed.
    signal_id: str | None = None
    # Required for TOO_SHORT: threshold in words.
    min_words: int | None = Field(default=None, ge=10, le=500)

    @model_validator(mode="after")
    def _kind_requires_its_parameter(self) -> FollowUpTrigger:
        if self.kind is TriggerKind.MISSING_SIGNAL and not self.signal_id:
            raise ValueError("missing_signal trigger requires signal_id")
        if self.kind is TriggerKind.TOO_SHORT and self.min_words is None:
            raise ValueError("too_short trigger requires min_words")
        return self


class ExpectedSignal(StrictModel):
    """A concept a substantive answer to this question should touch.

    ``keywords`` exist purely for mechanical coverage detection during the live
    interview. The post-interview pipeline re-evaluates coverage properly with a
    real model; this cheap version only decides whether to ask a follow-up.
    """

    id: str = Field(pattern=r"^[a-z0-9_]{2,48}$")
    description: str = Field(max_length=300)
    keywords: list[str] = Field(
        min_length=1,
        max_length=25,
        description="Lowercase surface forms indicating the concept was addressed",
    )


class FollowUp(StrictModel):
    id: str = Field(default_factory=lambda: new_id("fu"))
    text: str = Field(min_length=5, max_length=500)
    trigger: FollowUpTrigger
    # Lower fires first when several triggers match at once.
    order: int = Field(default=100, ge=0, le=999)


class Grounding(StrictModel):
    """Proof that a question was written for this candidate specifically.

    A question with no grounding is a generic question. Sections that are meant
    to be personalised assert that grounding is present.
    """

    source: str = Field(description="resume | job_description | github | recruiter_notes")
    reference: str = Field(max_length=300, description="e.g. 'Acme — Senior Engineer, 2021-2023'")
    detail: str = Field(max_length=600, description="The specific claim being probed")


class CodeSnippet(StrictModel):
    """A piece of the candidate's own code, shown while the question is asked.

    Never written or edited by a model. It is fetched verbatim from a public
    repository and attached by the compiler, because a question that shows
    someone code they did not write — or code subtly altered — is worse than
    asking nothing at all.

    ``url`` is a permalink to the exact lines, so a recruiter reading the report
    can open what the candidate was actually looking at.
    """

    id: str = Field(default_factory=lambda: new_id("snip"))
    language: str = Field(max_length=40)
    repository: str = Field(max_length=200, description="owner/name")
    path: str = Field(max_length=400)
    url: str = Field(max_length=600)
    start_line: int = Field(default=1, ge=1)
    authored_at: str | None = Field(default=None, description="ISO date of the commit")
    content: str = Field(min_length=1, max_length=8_000)

    @property
    def line_count(self) -> int:
        return self.content.count("\n") + 1


class Question(StrictModel):
    id: str = Field(default_factory=lambda: new_id("q"))
    text: str = Field(min_length=10, max_length=800)
    intent: str = Field(
        max_length=400, description="What this question is trying to establish, for the report"
    )
    competency_ids: list[str] = Field(default_factory=list)
    priority: Priority = Priority.IMPORTANT
    target_seconds: int = Field(default=150, ge=20, le=600)
    grounding: Grounding | None = None
    # Displayed on screen while this question is asked. The candidate needs
    # reading time before answering, which widens the silence allowance; see
    # domain/time_budget.silence_allowance_seconds.
    snippet: CodeSnippet | None = None
    expected_signals: list[ExpectedSignal] = Field(default_factory=list, max_length=6)
    follow_ups: list[FollowUp] = Field(default_factory=list, max_length=5)
    max_follow_ups: int = Field(default=2, ge=0, le=4)

    @model_validator(mode="after")
    def _followups_reference_real_signals(self) -> Question:
        known = {s.id for s in self.expected_signals}
        for follow_up in self.follow_ups:
            signal_id = follow_up.trigger.signal_id
            if signal_id is not None and signal_id not in known:
                raise ValueError(
                    f"follow-up {follow_up.id} triggers on unknown signal '{signal_id}'"
                )
        return self


class Section(StrictModel):
    id: str = Field(default_factory=lambda: new_id("sec"))
    kind: SectionKind
    title: str = Field(max_length=120)
    # Spoken verbatim (or near it) when entering the section. Pre-writing these
    # is what gives the backend cover to decide the next question while the
    # agent is still talking.
    transition_in: str = Field(min_length=3, max_length=600)
    priority: Priority = Priority.IMPORTANT
    questions: list[Question] = Field(default_factory=list, max_length=10)

    @property
    def target_seconds(self) -> int:
        return sum(q.target_seconds for q in self.questions)

    @model_validator(mode="after")
    def _non_conversational_sections_need_questions(self) -> Section:
        if self.kind not in {SectionKind.OPENING, SectionKind.CLOSING} and not self.questions:
            raise ValueError(f"section {self.kind} must contain at least one question")
        return self


class InterviewBlueprint(StrictModel):
    """The complete, pre-computed plan for one interview."""

    schema_version: str = BLUEPRINT_SCHEMA_VERSION
    id: str = Field(default_factory=lambda: new_id("bp"))
    interview_id: str

    role_title: str
    role_family: RoleFamily
    target_seniority: SeniorityLevel
    candidate_name: str
    total_minutes: int = Field(ge=10, le=45)

    # Spoken at the start. Demonstrates the interviewer already read the résumé,
    # which is the entire premise of never asking "tell me about yourself".
    introduction: str = Field(min_length=50, max_length=1500)
    # Persona and hard constraints handed to the realtime model for the session.
    interviewer_persona: str = Field(min_length=50, max_length=3000)
    sections: list[Section] = Field(min_length=1, max_length=8)
    closing: str = Field(min_length=20, max_length=1000)

    generation: GenerationMetadata | None = None

    @model_validator(mode="after")
    def _validate_structure(self) -> InterviewBlueprint:
        question_ids = [q.id for s in self.sections for q in s.questions]
        if len(question_ids) != len(set(question_ids)):
            raise ValueError("question ids must be unique across the blueprint")
        if not question_ids:
            raise ValueError("blueprint contains no questions")

        section_ids = [s.id for s in self.sections]
        if len(section_ids) != len(set(section_ids)):
            raise ValueError("section ids must be unique")

        # Planned content must fit the slot, with headroom for follow-ups and
        # the candidate's own questions. Overrunning is the default failure
        # mode of generated interviews, so it is rejected at the contract.
        planned = sum(s.target_seconds for s in self.sections)
        if planned > self.total_minutes * 60:
            raise ValueError(
                f"planned content {planned}s exceeds the {self.total_minutes * 60}s budget"
            )
        return self

    @property
    def essential_question_count(self) -> int:
        return sum(
            1 for s in self.sections for q in s.questions if q.priority is Priority.ESSENTIAL
        )

    def question_by_id(self, question_id: str) -> Question | None:
        for section in self.sections:
            for question in section.questions:
                if question.id == question_id:
                    return question
        return None

    def section_by_id(self, section_id: str) -> Section | None:
        return next((s for s in self.sections if s.id == section_id), None)


__all__ = [
    "CodeSnippet",
    "ExpectedSignal",
    "FollowUp",
    "FollowUpTrigger",
    "Grounding",
    "InterviewBlueprint",
    "Priority",
    "Question",
    "Section",
    "SectionKind",
    "TriggerKind",
]
