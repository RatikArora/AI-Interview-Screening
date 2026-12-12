"""Transcript and interview event contracts.

Timestamps are milliseconds from the start of the interview rather than wall
clock, so a transcript span can be turned into a media seek offset directly.
This is what makes "every finding cites evidence" actually clickable in the
recruiter report.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field, model_validator

from screening.schemas.common import StrictModel, new_id, utc_now


class Speaker(StrEnum):
    INTERVIEWER = "interviewer"
    CANDIDATE = "candidate"
    SYSTEM = "system"


class TurnKind(StrEnum):
    INTRODUCTION = "introduction"
    QUESTION = "question"
    FOLLOW_UP = "follow_up"
    ANSWER = "answer"
    TRANSITION = "transition"
    CLARIFICATION = "clarification"
    CLOSING = "closing"


class TranscriptTurn(StrictModel):
    id: str = Field(default_factory=lambda: new_id("turn"))
    speaker: Speaker
    kind: TurnKind
    text: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)

    # Links an answer back to what prompted it. Without this the analysis stage
    # cannot attribute evidence to a competency.
    section_id: str | None = None
    question_id: str | None = None
    follow_up_id: str | None = None

    # Realtime transcription confidence, when the provider supplies it.
    confidence: float | None = Field(default=None, ge=0, le=1)
    interrupted: bool = False

    @model_validator(mode="after")
    def _ordered_bounds(self) -> TranscriptTurn:
        if self.end_ms < self.start_ms:
            raise ValueError("end_ms cannot precede start_ms")
        return self

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def word_count(self) -> int:
        return len(self.text.split())


class EventType(StrEnum):
    """Observable interview events.

    These are facts about what happened, logged without interpretation. The
    analysis stage may reference them; nothing here is scored on its own, since
    a single dropped connection says nothing about a candidate.
    """

    SESSION_STARTED = "session_started"
    CONSENT_GRANTED = "consent_granted"
    CONSENT_DECLINED = "consent_declined"
    RECORDING_STARTED = "recording_started"
    RECORDING_STOPPED = "recording_stopped"
    SECTION_STARTED = "section_started"
    QUESTION_ASKED = "question_asked"
    FOLLOW_UP_ASKED = "follow_up_asked"
    # The moment the candidate started speaking, not the moment their words were
    # transcribed. The gap back to QUESTION_ASKED is thinking time; measuring it
    # from the transcript instead would include however long they then spoke for.
    ANSWER_STARTED = "answer_started"
    ANSWER_COMPLETED = "answer_completed"
    CANDIDATE_INTERRUPTED_AGENT = "candidate_interrupted_agent"
    CLARIFICATION_REQUESTED = "clarification_requested"
    SILENCE_TIMEOUT = "silence_timeout"
    CONNECTION_LOST = "connection_lost"
    CONNECTION_RESTORED = "connection_restored"
    # The interview tab went to the background and came back. Reported by the
    # browser, which is the only thing that can see it. Left uninterpreted on
    # purpose: this is what a person weighs against the transcript, not a score.
    FOCUS_LOST = "focus_lost"
    FOCUS_RETURNED = "focus_returned"
    SECTION_SKIPPED_FOR_TIME = "section_skipped_for_time"
    TIME_WARNING_GIVEN = "time_warning_given"
    SESSION_ENDED = "session_ended"
    AGENT_ERROR = "agent_error"


class InterviewEvent(StrictModel):
    id: str = Field(default_factory=lambda: new_id("evt"))
    type: EventType
    at_ms: int = Field(ge=0)
    recorded_at: datetime = Field(default_factory=utc_now)
    section_id: str | None = None
    question_id: str | None = None
    detail: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class Transcript(StrictModel):
    interview_id: str
    turns: list[TranscriptTurn] = Field(default_factory=list)
    events: list[InterviewEvent] = Field(default_factory=list)
    duration_ms: int = Field(default=0, ge=0)

    def answers_for(self, question_id: str) -> list[TranscriptTurn]:
        return [
            t for t in self.turns if t.question_id == question_id and t.speaker is Speaker.CANDIDATE
        ]

    def candidate_word_count(self) -> int:
        return sum(t.word_count for t in self.turns if t.speaker is Speaker.CANDIDATE)

    def talk_ratio(self) -> float:
        """Candidate share of spoken words. Healthy screening sits around 0.7+."""
        candidate = self.candidate_word_count()
        interviewer = sum(t.word_count for t in self.turns if t.speaker is Speaker.INTERVIEWER)
        total = candidate + interviewer
        return candidate / total if total else 0.0


__all__ = [
    "EventType",
    "InterviewEvent",
    "Speaker",
    "Transcript",
    "TranscriptTurn",
    "TurnKind",
]
