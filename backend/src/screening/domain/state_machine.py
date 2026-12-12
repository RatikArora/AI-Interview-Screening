"""The interview state machine.

No language model controls interview flow. This module does, and it is a pure
reducer: ``(state, observation) -> (state, directive, events)`` with no clocks,
no database, no network. Every decision is therefore reproducible, unit
testable, and replayable from a stored event log — which is what lets us defend
how any given interview was conducted.

The realtime agent is a mouth and a pair of ears. It reports what happened; this
decides what happens next.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum

from screening.domain.answer_evaluation import AnswerAssessment, assess_answer, select_follow_up
from screening.domain.time_budget import (
    Cursor,
    has_time_for_follow_up,
    is_running_late,
    next_scheduled_question,
)
from screening.schemas.blueprint import InterviewBlueprint, Question
from screening.schemas.transcript import EventType

# An answer shorter than this is treated as a non-answer (mumble, "yeah", or a
# transcription artefact) rather than a real response.
MINIMUM_ANSWER_WORDS = 4

# The floor and ceiling on a single question, follow-ups included.
#
# The floor exists because the interview used to leave a question the instant
# the silence watchdog fired — about twelve seconds — so a candidate who paused
# to think was moved past, and the answer they were composing arrived after the
# next question had already been asked and was recorded against it. Nothing may
# advance the interview before this, except the candidate saying they are done.
#
# The ceiling is what stops the floor turning into a hostage situation, and it
# covers the question and its follow-ups together: one topic, two minutes, then
# on regardless.
MIN_QUESTION_SECONDS = 60
MAX_QUESTION_SECONDS = 120


class Phase(StrEnum):
    NOT_STARTED = "not_started"
    AWAITING_CONSENT = "awaiting_consent"
    INTRODUCTION = "introduction"
    LISTENING = "listening"
    CLOSING = "closing"
    ENDED = "ended"


class EndReason(StrEnum):
    COMPLETED = "completed"
    TIME_EXPIRED = "time_expired"
    CANDIDATE_LEFT = "candidate_left"
    CONSENT_DECLINED = "consent_declined"
    TECHNICAL_FAILURE = "technical_failure"
    ABORTED_BY_RECRUITER = "aborted_by_recruiter"


# --- state -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InterviewState:
    """Complete interview position. Serialisable to Redis, restorable verbatim.

    Being frozen is deliberate: a reconnecting candidate is resumed by reloading
    the last persisted state, and mutation-in-place would make that unreliable.
    """

    blueprint_id: str
    phase: Phase = Phase.NOT_STARTED
    section_index: int = 0
    question_index: int = 0
    current_question_id: str | None = None
    current_section_id: str | None = None
    follow_ups_asked_here: int = 0
    asked_follow_up_ids: frozenset[str] = frozenset()
    asked_question_ids: tuple[str, ...] = ()
    shed_question_ids: tuple[str, ...] = ()
    elapsed_ms: int = 0
    consent_granted: bool = False
    time_warning_given: bool = False
    # Set when the current question's budget elapsed. The candidate is never
    # cut off; this only stops the interview reaching for another follow-up.
    current_question_overran: bool = False
    # When the current question was put to the candidate. The interview will
    # not move past it before MIN_QUESTION_SECONDS have passed, no matter what
    # arrives — a first attempt at speaking, a pause, or nothing at all.
    current_question_asked_ms: int = 0
    # Encouragements spoken during silence on this question. Reset per question
    # so the interviewer does not repeat itself, and capped so it does not
    # start talking over someone who simply prefers to think quietly.
    nudges_given: int = 0
    end_reason: EndReason | None = None

    @property
    def cursor(self) -> Cursor:
        return Cursor(self.section_index, self.question_index)

    @property
    def is_finished(self) -> bool:
        return self.phase is Phase.ENDED


# --- directives: what the agent should do next ------------------------------


@dataclass(frozen=True, slots=True)
class SpeakIntroduction:
    text: str


@dataclass(frozen=True, slots=True)
class AskQuestion:
    section_id: str
    question_id: str
    text: str
    # Section transition spoken immediately before the question, as one
    # utterance. Pre-written in the blueprint precisely so this costs nothing.
    preamble: str | None = None


@dataclass(frozen=True, slots=True)
class AskFollowUp:
    section_id: str
    question_id: str
    follow_up_id: str
    text: str


@dataclass(frozen=True, slots=True)
class SpeakNudge:
    """Encouragement during a silence, while the question stays where it is.

    Silence is the candidate thinking, and the minute belongs to them. This
    says so out loud instead of moving on — it spends no follow-up, advances
    no cursor, and is never recorded as a finding about anyone.
    """

    text: str


@dataclass(frozen=True, slots=True)
class SpeakClosing:
    text: str


@dataclass(frozen=True, slots=True)
class EndInterview:
    reason: EndReason


@dataclass(frozen=True, slots=True)
class Wait:
    """Nothing to say; keep listening."""


# What the interviewer says into a silence, in escalating order.
#
# A silence is not a failure to answer, it is someone deciding where to start.
# So the first one buys time, the second offers a way in, and only the third
# mentions moving on — and even then it is offered, not taken. The question is
# never withdrawn by the interviewer.
#
# The second is filled from the question's own expected signals, which are
# written and reviewed during preparation like everything else the interviewer
# says. That makes the hint specific to the question rather than a stock phrase:
# "you could start with how you decided what to index" rather than "take your
# time" a second time.
NUDGE_PATIENCE = "Take your time — there's no rush at all."
NUDGE_HINT = "No hurry. If it helps, you could start with {hint}."
NUDGE_HINT_GENERIC = (
    "No hurry. If it helps, start anywhere — what the problem was, or what you tried first."
)
NUDGE_OFFER = (
    "Still thinking? Say whatever you have, even half-formed — or if you'd rather come "
    "back to this one, just say so and we'll move on."
)
# Kept for tests and for anyone reading what the interviewer can say unprompted.
NUDGES = (NUDGE_PATIENCE, NUDGE_HINT_GENERIC, NUDGE_OFFER)
MAX_NUDGES = 3

Directive = (
    SpeakIntroduction | AskQuestion | AskFollowUp | SpeakNudge | SpeakClosing | EndInterview | Wait
)


# --- observations: what the agent reports -----------------------------------


@dataclass(frozen=True, slots=True)
class Begin:
    at_ms: int = 0


@dataclass(frozen=True, slots=True)
class ConsentGranted:
    at_ms: int


@dataclass(frozen=True, slots=True)
class ConsentDeclined:
    at_ms: int


@dataclass(frozen=True, slots=True)
class AgentFinishedSpeaking:
    at_ms: int


@dataclass(frozen=True, slots=True)
class AnswerReceived:
    text: str
    at_ms: int
    # The candidate asked to move on ("next question", "I don't know"). The
    # answer still goes in the transcript — refusing to guess is real evidence —
    # but it earns no follow-up, because pressing someone who has just said they
    # have nothing is the interviewer being deaf rather than thorough.
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class SilenceTimeout:
    at_ms: int


@dataclass(frozen=True, slots=True)
class QuestionTimeExpired:
    """The current question's budget ran out while the candidate was answering.

    Never interrupts. It marks the question as owed no more time, so the next
    time the candidate stops speaking the interview moves on instead of
    reaching for a follow-up. Cutting someone off mid-sentence would produce a
    truncated answer, and a truncated answer reads in the report as weak
    evidence — punishing the candidate for the interviewer's clock.
    """

    at_ms: int


@dataclass(frozen=True, slots=True)
class RepeatRequested:
    """The candidate asked to hear the current question again.

    Deliberately does not advance anything: no follow-up budget spent, no cursor
    moved, no event that could later read as hesitation. Asking to hear a
    question twice is not a finding about anyone.
    """

    at_ms: int


@dataclass(frozen=True, slots=True)
class Abort:
    reason: EndReason
    at_ms: int


Observation = (
    Begin
    | ConsentGranted
    | ConsentDeclined
    | AgentFinishedSpeaking
    | AnswerReceived
    | SilenceTimeout
    | RepeatRequested
    | QuestionTimeExpired
    | Abort
)


@dataclass(frozen=True, slots=True)
class Transition:
    state: InterviewState
    directive: Directive
    events: tuple[tuple[EventType, dict[str, str | int | float | bool | None]], ...] = field(
        default_factory=tuple
    )


def _nudge_text(already_given: int, question: Question | None) -> str:
    """The next thing to say into a silence on this question.

    The hint is the question's own first expected signal — pre-written during
    preparation, so this stays inside the rule that the interviewer speaks only
    reviewed words. A question with no signals falls back to a general opening,
    which is still better than repeating "take your time".
    """
    if already_given == 0:
        return NUDGE_PATIENCE
    if already_given == 1:
        signals = question.expected_signals if question else []
        if signals:
            hint = signals[0].description.rstrip(".")
            # Lower-cased so it reads as the middle of a sentence rather than a
            # heading spliced into speech.
            return NUDGE_HINT.format(hint=hint[0].lower() + hint[1:])
        return NUDGE_HINT_GENERIC
    return NUDGE_OFFER


class InterviewMachine:
    """Drives one interview from one blueprint. Holds no mutable state itself."""

    def __init__(self, blueprint: InterviewBlueprint, *, require_consent: bool = True) -> None:
        self._blueprint = blueprint
        self._require_consent = require_consent

    @property
    def blueprint(self) -> InterviewBlueprint:
        return self._blueprint

    def initial_state(self) -> InterviewState:
        return InterviewState(
            blueprint_id=self._blueprint.id,
            phase=Phase.AWAITING_CONSENT if self._require_consent else Phase.NOT_STARTED,
        )

    def remaining_seconds(self, state: InterviewState) -> int:
        return max(0, self._blueprint.total_minutes * 60 - state.elapsed_ms // 1000)

    # --- reducer ------------------------------------------------------------

    def advance(self, state: InterviewState, observation: Observation) -> Transition:
        if state.is_finished:
            return Transition(state, EndInterview(state.end_reason or EndReason.COMPLETED))

        state = replace(state, elapsed_ms=max(state.elapsed_ms, observation.at_ms))

        match observation:
            case Abort(reason=reason):
                return self._end(state, reason)
            case ConsentDeclined():
                return self._end(state, EndReason.CONSENT_DECLINED)
            case ConsentGranted():
                return self._on_consent(state)
            case Begin():
                return self._on_begin(state)
            case AgentFinishedSpeaking():
                return self._on_agent_finished(state)
            case RepeatRequested():
                return self._on_repeat(state)
            case QuestionTimeExpired():
                # Silent by design: nothing is said, nothing is interrupted.
                return Transition(replace(state, current_question_overran=True), Wait())
            case AnswerReceived(text=text, skipped=skipped):
                return self._on_answer(state, text, skipped=skipped)
            case SilenceTimeout():
                return self._on_silence(state)

    # --- handlers -----------------------------------------------------------

    def _on_consent(self, state: InterviewState) -> Transition:
        if state.consent_granted:
            return Transition(state, Wait())
        granted = replace(state, consent_granted=True, phase=Phase.NOT_STARTED)
        return Transition(
            granted,
            Wait(),
            ((EventType.CONSENT_GRANTED, {}), (EventType.RECORDING_STARTED, {})),
        )

    def _on_begin(self, state: InterviewState) -> Transition:
        if self._require_consent and not state.consent_granted:
            return Transition(state, Wait())
        if state.phase is not Phase.NOT_STARTED:
            return Transition(state, Wait())

        events: list[tuple[EventType, dict[str, str | int | float | bool | None]]] = [
            (EventType.SESSION_STARTED, {})
        ]
        # When consent came from the pre-flight screen the spoken flow never
        # runs, so this is the only place RECORDING_STARTED can be emitted —
        # and that event is what actually starts the recorder.
        if not self._require_consent:
            events.append((EventType.RECORDING_STARTED, {}))

        return Transition(
            replace(state, phase=Phase.INTRODUCTION, consent_granted=True),
            SpeakIntroduction(self._blueprint.introduction),
            tuple(events),
        )

    def _on_agent_finished(self, state: InterviewState) -> Transition:
        """Only the introduction and the closing need an explicit hand-back.

        Questions and follow-ups put the machine straight into LISTENING, since
        the agent transitions from speaking to listening on its own.
        """
        if state.phase is Phase.INTRODUCTION:
            return self._ask_next(state)
        if state.phase is Phase.CLOSING:
            return self._end(state, EndReason.COMPLETED)
        return Transition(state, Wait())

    def _on_repeat(self, state: InterviewState) -> Transition:
        """Say the current question again, unchanged.

        Returns the same state deliberately. The candidate stays where they
        were, the follow-up budget is untouched, and nothing is logged that a
        reader could later mistake for a signal about them.
        """
        if state.phase is not Phase.LISTENING or state.current_question_id is None:
            return Transition(state, Wait())

        question = self._blueprint.question_by_id(state.current_question_id)
        if question is None:  # pragma: no cover - blueprint integrity is validated
            return Transition(state, Wait())

        return Transition(
            state,
            AskQuestion(
                section_id=state.current_section_id or "",
                question_id=question.id,
                text=question.text,
            ),
        )

    def _on_silence(self, state: InterviewState) -> Transition:
        """Nobody has said anything yet. The question stays exactly where it is.

        Silence used to be routed through the answer path, which meant a pause
        was assessed as an empty answer and the interview moved on — twelve
        seconds after asking, before the candidate had begun. The minute after
        a question belongs to them, so this only ever encourages, and only
        while there is still time on this question.
        """
        if state.phase is not Phase.LISTENING or state.current_question_id is None:
            return Transition(state, Wait())

        held_seconds = max(0, state.elapsed_ms - state.current_question_asked_ms) // 1000
        if held_seconds >= MAX_QUESTION_SECONDS:
            # Two minutes of nothing. Move on rather than sit here — but this is
            # the only silence that ever advances the interview.
            return self._on_answer(state, "", silent=True)

        if state.nudges_given >= MAX_NUDGES:
            # Said everything worth saying. Sitting quietly beats filling their
            # thinking time with more of our talking.
            return Transition(state, Wait())

        question = self._blueprint.question_by_id(state.current_question_id)
        text = _nudge_text(state.nudges_given, question)
        return Transition(
            replace(state, nudges_given=state.nudges_given + 1),
            SpeakNudge(text=text),
            ((EventType.SILENCE_TIMEOUT, {"question_id": state.current_question_id}),),
        )

    def _on_answer(
        self, state: InterviewState, text: str, *, silent: bool = False, skipped: bool = False
    ) -> Transition:
        if state.phase is not Phase.LISTENING or state.current_question_id is None:
            return Transition(state, Wait())

        question = self._blueprint.question_by_id(state.current_question_id)
        if question is None:  # pragma: no cover - blueprint integrity is validated
            return self._advance_cursor_and_ask(state)

        events: list[tuple[EventType, dict[str, str | int | float | bool | None]]] = [
            (
                EventType.SILENCE_TIMEOUT if silent else EventType.ANSWER_COMPLETED,
                {"question_id": question.id, "words": len(text.split())},
            )
        ]

        # How long this question has actually had. A question asked and left
        # after twenty seconds of silence is not a question that was asked: in
        # a real interview the first two were abandoned before the candidate
        # had finished drawing breath, and their answers then landed against
        # whatever had been asked next.
        held_seconds = max(0, state.elapsed_ms - state.current_question_asked_ms) // 1000
        under_minimum = held_seconds < MIN_QUESTION_SECONDS and not skipped

        # An overrun question gets no further follow-ups: the candidate has
        # already had its whole budget, so the interview moves on at the next
        # natural pause rather than extending a question that is already late.
        budget_left = (
            state.follow_ups_asked_here < question.max_follow_ups
            and not state.current_question_overran
            and not skipped
        )
        fits = has_time_for_follow_up(self._blueprint, state.cursor, self.remaining_seconds(state))

        if budget_left and fits:
            assessment = assess_answer(question, text)
            # A non-answer should not be rewarded with a probing follow-up, but
            # it is worth one gentle re-ask.
            if silent or assessment.word_count < MINIMUM_ANSWER_WORDS:
                assessment = _as_non_answer(assessment)
            follow_up = select_follow_up(question, assessment, state.asked_follow_up_ids)

            if follow_up is not None:
                return Transition(
                    replace(
                        state,
                        follow_ups_asked_here=state.follow_ups_asked_here + 1,
                        asked_follow_up_ids=state.asked_follow_up_ids | {follow_up.id},
                    ),
                    AskFollowUp(
                        section_id=state.current_section_id or "",
                        question_id=question.id,
                        follow_up_id=follow_up.id,
                        text=follow_up.text,
                    ),
                    (*events, (EventType.FOLLOW_UP_ASKED, {"follow_up_id": follow_up.id})),
                )

        # Every path that does not ask something arrives here, and this is the
        # only place the interview may leave a question. It has to be the last
        # word: the check used to sit above the follow-up block, so whenever a
        # follow-up was affordable but none actually matched, control fell
        # straight through to advancing and the minimum was skipped. In a real
        # interview that moved on after 20 seconds, then 24, then 7.
        if under_minimum:
            return Transition(state, Wait(), tuple(events))

        moved = self._advance_cursor_and_ask(state)
        return Transition(moved.state, moved.directive, (*events, *moved.events))

    def _advance_cursor_and_ask(self, state: InterviewState) -> Transition:
        """Step past the current question, then schedule whatever fits next."""
        section = self._blueprint.sections[state.section_index]
        if state.question_index + 1 < len(section.questions):
            nxt = replace(state, question_index=state.question_index + 1)
        else:
            nxt = replace(state, section_index=state.section_index + 1, question_index=0)
        return self._ask_next(nxt)

    def _ask_next(self, state: InterviewState) -> Transition:
        remaining = self.remaining_seconds(state)
        scheduled, shed = next_scheduled_question(self._blueprint, state.cursor, remaining)

        events: list[tuple[EventType, dict[str, str | int | float | bool | None]]] = [
            (EventType.SECTION_SKIPPED_FOR_TIME, {"question_id": qid}) for qid in shed
        ]

        if scheduled is None:
            closing = replace(
                state,
                phase=Phase.CLOSING,
                current_question_id=None,
                shed_question_ids=state.shed_question_ids + tuple(shed),
            )
            return Transition(closing, SpeakClosing(self._blueprint.closing), tuple(events))

        section = self._blueprint.sections[scheduled.cursor.section_index]
        entering_new_section = scheduled.section_id != state.current_section_id
        if entering_new_section:
            events.append((EventType.SECTION_STARTED, {"section_id": section.id}))

        # One spoken warning when the schedule tightens, so the ending does not
        # feel abrupt to the candidate.
        warned = state.time_warning_given
        preamble = section.transition_in if entering_new_section else None
        if not warned and is_running_late(self._blueprint, scheduled.cursor, remaining):
            warned = True
            events.append((EventType.TIME_WARNING_GIVEN, {}))
            notice = "We're coming up on time, so let's cover a couple more things."
            preamble = f"{preamble} {notice}" if preamble else notice

        events.append((EventType.QUESTION_ASKED, {"question_id": scheduled.question.id}))

        return Transition(
            replace(
                state,
                phase=Phase.LISTENING,
                section_index=scheduled.cursor.section_index,
                question_index=scheduled.cursor.question_index,
                current_question_id=scheduled.question.id,
                current_section_id=scheduled.section_id,
                follow_ups_asked_here=0,
                current_question_overran=False,
                current_question_asked_ms=state.elapsed_ms,
                nudges_given=0,
                asked_question_ids=(*state.asked_question_ids, scheduled.question.id),
                shed_question_ids=state.shed_question_ids + tuple(shed),
                time_warning_given=warned,
            ),
            AskQuestion(
                section_id=scheduled.section_id,
                question_id=scheduled.question.id,
                text=scheduled.question.text,
                preamble=preamble,
            ),
            tuple(events),
        )

    def _end(self, state: InterviewState, reason: EndReason) -> Transition:
        ended = replace(state, phase=Phase.ENDED, end_reason=reason)
        return Transition(
            ended,
            EndInterview(reason),
            ((EventType.SESSION_ENDED, {"reason": reason.value}),),
        )


def _as_non_answer(_assessment: AnswerAssessment) -> AnswerAssessment:
    """Collapse silence or a mumble into "nothing was said".

    Every content-based trigger is suppressed: asking "you didn't mention
    rollback" of someone who said nothing at all is nonsense, and criticising
    missing specifics in a non-answer picks the wrong follow-up entirely. Only a
    short-answer trigger — a gentle re-ask — survives.
    """
    return AnswerAssessment(
        word_count=0,
        covered_signal_ids=frozenset(),
        missing_signal_ids=frozenset(),
        expressed_uncertainty=False,
        has_personal_ownership=True,
        has_specifics=True,
    )


__all__ = [
    "Abort",
    "AgentFinishedSpeaking",
    "AnswerReceived",
    "AskFollowUp",
    "AskQuestion",
    "Begin",
    "ConsentDeclined",
    "ConsentGranted",
    "Directive",
    "EndInterview",
    "EndReason",
    "InterviewMachine",
    "InterviewState",
    "Observation",
    "Phase",
    "QuestionTimeExpired",
    "RepeatRequested",
    "SilenceTimeout",
    "SpeakClosing",
    "SpeakIntroduction",
    "Transition",
    "Wait",
]
