"""The candidate-facing edges: what the screen is told, and what it may say back.

Two things matter here. The browser must never receive anything it could read
ahead from, and the one message it is allowed to send must not be a way to steer
the interview.
"""

from __future__ import annotations

import json

from screening.domain.state_machine import (
    AgentFinishedSpeaking,
    AnswerReceived,
    AskFollowUp,
    AskQuestion,
    Begin,
    ConsentGranted,
    InterviewMachine,
    InterviewState,
    Phase,
    QuestionTimeExpired,
    RepeatRequested,
    Wait,
)
from screening.realtime.channel import Inbound, parse_inbound
from screening.schemas.blueprint import Section, SectionKind
from screening.schemas.transcript import EventType
from tests.factories import make_blueprint, make_question, missing_signal_follow_up

# --- inbound ----------------------------------------------------------------


def test_a_repeat_message_is_understood() -> None:
    assert parse_inbound(json.dumps({"type": "repeat"}).encode()) is Inbound.REPEAT


def test_anything_else_from_the_browser_is_discarded() -> None:
    """The browser is untrusted input; the vocabulary is fixed."""
    for payload in (
        b"not json at all",
        json.dumps({"type": "skip_question"}).encode(),
        json.dumps({"type": "end_interview"}).encode(),
        json.dumps({"no_type": True}).encode(),
        json.dumps(["repeat"]).encode(),
        b"\xff\xfe invalid utf-8",
    ):
        assert parse_inbound(payload) is None


# --- repeat -----------------------------------------------------------------


def _listening() -> tuple[InterviewMachine, InterviewState]:
    machine = InterviewMachine(make_blueprint(), require_consent=False)
    state = machine.advance(machine.initial_state(), Begin(at_ms=0)).state
    state = machine.advance(state, AgentFinishedSpeaking(at_ms=1_000)).state
    return machine, state


def test_repeating_asks_the_same_question_again() -> None:
    machine, state = _listening()
    before = state

    transition = machine.advance(state, RepeatRequested(at_ms=5_000))

    assert isinstance(transition.directive, AskQuestion)
    assert transition.directive.question_id == before.current_question_id


def test_repeating_changes_nothing_and_records_nothing() -> None:
    """Asking to hear a question twice is not a finding about anyone.

    No cursor movement, no follow-up budget spent, and no event that a reader
    could later mistake for hesitation.
    """
    machine, state = _listening()

    transition = machine.advance(state, RepeatRequested(at_ms=5_000))

    assert transition.state.question_index == state.question_index
    assert transition.state.section_index == state.section_index
    assert transition.state.follow_ups_asked_here == state.follow_ups_asked_here
    assert transition.events == ()


def test_repeating_before_a_question_is_ignored() -> None:
    machine = InterviewMachine(make_blueprint(), require_consent=False)
    state = machine.initial_state()

    transition = machine.advance(state, RepeatRequested(at_ms=100))

    # The clock always advances; nothing about the interview's position does.
    assert transition.state.phase is state.phase
    assert transition.state.current_question_id is None
    assert transition.events == ()


# --- the per-question countdown ---------------------------------------------


def test_time_expiring_says_nothing_and_moves_nothing() -> None:
    """The countdown is a pacing signal, never an interruption.

    Cutting someone off mid-sentence produces a truncated answer, and a
    truncated answer reads in the report as weak evidence — penalising the
    candidate for the interviewer's clock.
    """
    machine, state = _listening()

    transition = machine.advance(state, QuestionTimeExpired(at_ms=200_000))

    assert isinstance(transition.directive, Wait)
    assert transition.events == ()
    assert transition.state.current_question_id == state.current_question_id
    assert transition.state.current_question_overran is True


def test_an_overrun_question_gets_no_further_follow_ups() -> None:
    """What the timer actually buys: the interview moves on at the next pause."""
    blueprint = make_blueprint(
        sections=[
            Section(
                id="sec_1",
                kind=SectionKind.EXPERIENCE_DEEP_DIVE,
                title="Billing",
                transition_in="Let's start with billing.",
                questions=[
                    make_question(
                        qid="q1",
                        signals=[("rollback", ["rollback"])],
                        follow_ups=[missing_signal_follow_up("rollback")],
                    ),
                    make_question(qid="q2"),
                ],
            )
        ]
    )
    machine = InterviewMachine(blueprint, require_consent=False)
    state = machine.advance(machine.initial_state(), Begin(at_ms=0)).state
    state = machine.advance(state, AgentFinishedSpeaking(at_ms=1_000)).state

    # An answer missing the signal would normally earn the prepared follow-up.
    without_overrun = machine.advance(
        state, AnswerReceived(text="We shipped it carefully", at_ms=5_000)
    )
    assert isinstance(without_overrun.directive, AskFollowUp)

    # Once the budget has elapsed, the same answer moves the interview on.
    overrun = machine.advance(state, QuestionTimeExpired(at_ms=200_000)).state
    after = machine.advance(overrun, AnswerReceived(text="We shipped it carefully", at_ms=205_000))
    assert isinstance(after.directive, AskQuestion)
    assert after.directive.question_id == "q2"


def test_the_overrun_flag_resets_on_the_next_question() -> None:
    machine, state = _listening()
    overrun = machine.advance(state, QuestionTimeExpired(at_ms=200_000)).state

    moved = machine.advance(
        overrun, AnswerReceived(text="Done and dusted, honestly", at_ms=205_000)
    )

    assert moved.state.current_question_overran is False


# --- consent granted before the call ----------------------------------------


def test_preflight_consent_still_starts_the_recorder() -> None:
    """The recorder is driven by RECORDING_STARTED.

    When consent arrives from the pre-flight screen the spoken flow never runs,
    so this is the only place that event can be emitted — and without it the
    interview would be conducted with nothing recording.
    """
    machine = InterviewMachine(make_blueprint(), require_consent=False)

    transition = machine.advance(machine.initial_state(), Begin(at_ms=0))
    emitted = [event for event, _ in transition.events]

    assert EventType.SESSION_STARTED in emitted
    assert EventType.RECORDING_STARTED in emitted
    assert transition.state.consent_granted is True


def test_spoken_consent_does_not_double_fire_the_recorder() -> None:
    """The spoken path already emits it on consent; Begin must not emit it again."""
    machine = InterviewMachine(make_blueprint(), require_consent=True)
    state = machine.initial_state()
    assert state.phase is Phase.AWAITING_CONSENT

    granted = machine.advance(state, ConsentGranted(at_ms=0))
    assert EventType.RECORDING_STARTED in [event for event, _ in granted.events]

    begun = machine.advance(granted.state, Begin(at_ms=100))
    assert EventType.RECORDING_STARTED not in [event for event, _ in begun.events]
