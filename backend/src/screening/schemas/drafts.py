"""What the model is actually asked to produce during preparation.

A draft is everything a model is genuinely good at — what to ask, why, how to
phrase it, what a strong answer contains — and nothing it is bad at. Identifier
generation, second-level time allocation and budget fitting are arithmetic, and
asking a model to do arithmetic inside a large JSON document is the surest way
to burn three repair attempts on a blueprint that overran its slot by 40
seconds.

``services.preparation.compiler`` turns a draft into a validated
``InterviewBlueprint``.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from screening.schemas.blueprint import (
    FollowUpTrigger,
    Grounding,
    Priority,
    SectionKind,
)
from screening.schemas.common import StrictModel


class Depth(StrEnum):
    """Relative time weight. Converted to seconds by the compiler."""

    BRIEF = "brief"
    STANDARD = "standard"
    DEEP = "deep"


class DraftSignal(StrictModel):
    id: str = Field(pattern=r"^[a-z0-9_]{2,48}$")
    description: str = Field(max_length=300)
    keywords: list[str] = Field(min_length=1, max_length=25)


class DraftFollowUp(StrictModel):
    text: str = Field(min_length=5, max_length=500)
    trigger: FollowUpTrigger


class DraftQuestion(StrictModel):
    text: str = Field(min_length=10, max_length=800)

    intent: str = Field(max_length=400)
    competency_ids: list[str] = Field(default_factory=list)
    priority: Priority = Priority.IMPORTANT
    depth: Depth = Depth.STANDARD
    grounding: Grounding | None = None
    # The id of one of the code snippets the writer was shown — never the code
    # itself. The compiler substitutes the real file. A model that could emit
    # the content could also emit code the candidate never wrote, and showing
    # someone fabricated code attributed to them is the worst thing this system
    # could do.
    snippet_id: str | None = Field(
        default=None, description="Exact id of a supplied snippet, or null"
    )
    expected_signals: list[DraftSignal] = Field(default_factory=list, max_length=6)
    follow_ups: list[DraftFollowUp] = Field(default_factory=list, max_length=5)

    @field_validator("text")
    @classmethod
    def _one_question_at_a_time(cls, value: str) -> str:
        """Reject a question that asks more than one thing.

        The prompt says this and a model still stacked three asks into a
        sentence, in an interview a real candidate abandoned after twice
        telling the interviewer it was asking too many questions. A spoken
        question with two question marks cannot be answered as one, so this is
        worth a repair attempt rather than a live failure.

        Only the unambiguous case is caught. A question joined by "and" may be
        one thought, and rejecting those would fight the writer over grammar.
        """
        if value.count("?") > 1:
            raise ValueError(
                "ask one thing per question: this contains more than one question mark. "
                "Put the second ask in follow_ups."
            )
        return value


class DraftSection(StrictModel):
    kind: SectionKind
    title: str = Field(max_length=120)
    transition_in: str = Field(min_length=3, max_length=600)
    priority: Priority = Priority.IMPORTANT
    questions: list[DraftQuestion] = Field(min_length=1, max_length=8)


class BlueprintDraft(StrictModel):
    """Assembled locally from the agents' outputs, then handed to the compiler."""

    introduction: str = Field(min_length=50, max_length=1500)
    interviewer_persona: str = Field(min_length=50, max_length=3000)
    sections: list[DraftSection] = Field(min_length=2, max_length=7)
    closing: str = Field(min_length=20, max_length=1000)


# --- per-agent outputs -----------------------------------------------------
#
# Each of these is one agent's entire job. They are small on purpose: a short,
# tightly-scoped output validates on the first attempt far more reliably than a
# whole interview emitted in one shot.


FOCUS_MAX_CHARS = 600


class PlannedSection(StrictModel):
    """The architect's brief for one section. Contains no question text."""

    kind: SectionKind
    title: str = Field(max_length=120)
    priority: Priority = Priority.IMPORTANT
    focus: str = Field(
        description="What this section must establish, and which of the candidate's "
        "actual work it should draw on",
    )
    competency_ids: list[str] = Field(min_length=1, max_length=4)
    question_count: int = Field(ge=1, le=5)
    depth: Depth = Depth.STANDARD

    @field_validator("focus")
    @classmethod
    def _trim(cls, value: str) -> str:
        """Trim an over-long brief rather than throw the whole plan away.

        Observed live: the architect wrote one section brief a few characters
        past the cap and the entire plan was rejected — after the single most
        expensive call in preparation. The cap exists to stop the brief turning
        into the section itself, and truncation enforces that just as well.
        """
        if len(value) <= FOCUS_MAX_CHARS:
            return value
        return value[: FOCUS_MAX_CHARS - 1].rstrip() + "…"


class InterviewPlan(StrictModel):
    """Section-level structure, decided before any question is written."""

    sections: list[PlannedSection] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def _has_both_ends(self) -> InterviewPlan:
        """An interview opens gently and lets the candidate ask something.

        The prompt says so and the architect still dropped the closing section
        on some runs, producing an interview that ends the moment the last
        technical question is answered. Enforced here so the gateway's repair
        loop fixes it, rather than a candidate discovering it live.
        """
        if self.sections[0].kind is not SectionKind.OPENING:
            raise ValueError("the first section must be an `opening` section")
        if self.sections[-1].kind is not SectionKind.CANDIDATE_QUESTIONS:
            raise ValueError("the last section must be a `candidate_questions` section")
        return self


class SectionQuestions(StrictModel):
    """One section writer's output: the questions for its assigned section."""

    transition_in: str = Field(min_length=3, max_length=600)
    questions: list[DraftQuestion] = Field(min_length=1, max_length=5)


class InterviewVoice(StrictModel):
    """Everything the interviewer says that is not a question."""

    introduction: str = Field(min_length=50, max_length=1500)
    interviewer_persona: str = Field(min_length=50, max_length=3000)
    closing: str = Field(min_length=20, max_length=1000)


__all__ = [
    "BlueprintDraft",
    "Depth",
    "DraftFollowUp",
    "DraftQuestion",
    "DraftSection",
    "DraftSignal",
    "InterviewPlan",
    "InterviewVoice",
    "PlannedSection",
    "SectionQuestions",
]
