"""The interview state machine must be completely predictable.

These tests are the safety net for the one component where a bug is visible to a
candidate in real time and cannot be undone.
"""

from __future__ import annotations

from dataclasses import replace

from screening.domain.state_machine import (
    MAX_NUDGES,
    MAX_QUESTION_SECONDS,
    MIN_QUESTION_SECONDS,
    NUDGE_OFFER,
    NUDGE_PATIENCE,
    NUDGES,
    Abort,
    AgentFinishedSpeaking,
    AnswerReceived,
    AskFollowUp,
    AskQuestion,
    Begin,
    ConsentDeclined,
    ConsentGranted,
    EndInterview,
    EndReason,
    InterviewMachine,
    InterviewState,
    Phase,
    SilenceTimeout,
    SpeakClosing,
    SpeakIntroduction,
    SpeakNudge,
    Wait,
)
from screening.schemas.blueprint import Priority, Section, SectionKind
from screening.schemas.transcript import EventType
from tests.factories import (
    make_blueprint,
    make_question,
    missing_signal_follow_up,
    short_answer_follow_up,
)

DETAILED_ANSWER = (
    "I owned the cutover. We had about 40 thousand active subscriptions, so I chose a "
    "dual-write approach instead of a hard switch because the reconciliation risk was "
    "lower. I wrote the rollback path first and we rehearsed it twice in staging."
)
VAGUE_ANSWER = "We did the migration and it went well overall."


def _consented(machine: InterviewMachine) -> InterviewState:
    state = machine.initial_state()
    return machine.advance(state, ConsentGranted(at_ms=0)).state


class TestConsentGate:
    def test_interview_cannot_begin_before_consent(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.initial_state()
        assert state.phase is Phase.AWAITING_CONSENT

        transition = machine.advance(state, Begin(at_ms=0))

        assert isinstance(transition.directive, Wait)
        assert transition.state.phase is Phase.AWAITING_CONSENT

    def test_declining_consent_ends_the_interview(self) -> None:
        machine = InterviewMachine(make_blueprint())
        transition = machine.advance(machine.initial_state(), ConsentDeclined(at_ms=100))

        assert isinstance(transition.directive, EndInterview)
        assert transition.state.end_reason is EndReason.CONSENT_DECLINED

    def test_consent_emits_recording_started(self) -> None:
        machine = InterviewMachine(make_blueprint())
        transition = machine.advance(machine.initial_state(), ConsentGranted(at_ms=0))

        assert EventType.RECORDING_STARTED in [e for e, _ in transition.events]
        assert transition.state.consent_granted


class TestHappyPath:
    def test_opens_with_the_personalised_introduction(self) -> None:
        machine = InterviewMachine(make_blueprint())
        transition = machine.advance(_consented(machine), Begin(at_ms=0))

        assert isinstance(transition.directive, SpeakIntroduction)
        assert "Priya" in transition.directive.text
        # The whole premise of the product: never ask this.
        assert "tell me about yourself" not in transition.directive.text.lower()

    def test_first_question_carries_its_section_transition(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state

        transition = machine.advance(state, AgentFinishedSpeaking(at_ms=20_000))

        assert isinstance(transition.directive, AskQuestion)
        assert transition.directive.question_id == "q1"
        assert transition.directive.preamble == (
            "I'd like to start with the billing migration at Acme."
        )
        assert transition.state.phase is Phase.LISTENING

    def test_a_complete_answer_moves_to_the_next_question(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=20_000)).state

        transition = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=140_000))

        assert isinstance(transition.directive, AskQuestion)
        assert transition.directive.question_id == "q2"

    def test_interview_runs_to_completion_and_ends_once(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=15_000)).state

        clock = 15_000
        directive = None
        for _ in range(20):
            clock += 120_000
            transition = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=clock))
            state, directive = transition.state, transition.directive
            if isinstance(directive, SpeakClosing):
                break

        assert isinstance(directive, SpeakClosing)
        ended = machine.advance(state, AgentFinishedSpeaking(at_ms=clock + 10_000))
        assert isinstance(ended.directive, EndInterview)
        assert ended.state.end_reason is EndReason.COMPLETED

        # A finished interview stays finished no matter what arrives late.
        after = machine.advance(ended.state, AnswerReceived("hello?", at_ms=clock + 90_000))
        assert isinstance(after.directive, EndInterview)


class TestFollowUps:
    def test_missing_signal_triggers_its_prepared_follow_up(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=10_000)).state

        transition = machine.advance(state, AnswerReceived(VAGUE_ANSWER, at_ms=60_000))

        assert isinstance(transition.directive, AskFollowUp)
        assert transition.directive.follow_up_id == "fu_rollback"

    def test_covering_the_signal_skips_the_follow_up(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=10_000)).state

        # Past the per-question floor, so what is being measured is the
        # follow-up decision rather than the dwell.
        transition = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=90_000))

        assert isinstance(transition.directive, AskQuestion)

    def test_the_same_follow_up_is_never_asked_twice(self) -> None:
        blueprint = make_blueprint(
            sections=[
                Section(
                    id="sec_only",
                    kind=SectionKind.EXPERIENCE_DEEP_DIVE,
                    title="Deep dive",
                    transition_in="Let's start with your recent work.",
                    questions=[
                        make_question(
                            qid="q1",
                            priority=Priority.ESSENTIAL,
                            signals=[("rollback", ["rollback"])],
                            follow_ups=[missing_signal_follow_up("rollback")],
                            max_follow_ups=3,
                        )
                    ],
                )
            ]
        )
        machine = InterviewMachine(blueprint)
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=10_000)).state

        first = machine.advance(state, AnswerReceived(VAGUE_ANSWER, at_ms=60_000))
        assert isinstance(first.directive, AskFollowUp)

        second = machine.advance(first.state, AnswerReceived(VAGUE_ANSWER, at_ms=120_000))
        assert not isinstance(second.directive, AskFollowUp)

    def test_follow_up_budget_is_respected(self) -> None:
        blueprint = make_blueprint(
            sections=[
                Section(
                    id="sec_only",
                    kind=SectionKind.EXPERIENCE_DEEP_DIVE,
                    title="Deep dive",
                    transition_in="Let's begin.",
                    questions=[
                        make_question(
                            qid="q1",
                            priority=Priority.ESSENTIAL,
                            signals=[("rollback", ["rollback"]), ("scale", ["scale"])],
                            follow_ups=[
                                missing_signal_follow_up("rollback", order=1),
                                missing_signal_follow_up("scale", order=2),
                            ],
                            max_follow_ups=1,
                        )
                    ],
                )
            ]
        )
        machine = InterviewMachine(blueprint)
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=10_000)).state

        first = machine.advance(state, AnswerReceived(VAGUE_ANSWER, at_ms=60_000))
        assert isinstance(first.directive, AskFollowUp)

        second = machine.advance(first.state, AnswerReceived(VAGUE_ANSWER, at_ms=120_000))
        assert isinstance(second.directive, SpeakClosing)

    def test_silence_earns_one_gentle_reask_not_a_probe(self) -> None:
        blueprint = make_blueprint(
            sections=[
                Section(
                    id="sec_only",
                    kind=SectionKind.EXPERIENCE_DEEP_DIVE,
                    title="Deep dive",
                    transition_in="Let's begin.",
                    questions=[
                        make_question(
                            qid="q1",
                            priority=Priority.ESSENTIAL,
                            signals=[("rollback", ["rollback"])],
                            follow_ups=[
                                missing_signal_follow_up("rollback", order=1),
                                short_answer_follow_up(min_words=30, order=5),
                            ],
                        )
                    ],
                )
            ]
        )
        machine = InterviewMachine(blueprint)
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=10_000)).state

        # Silence is thinking time, and the minute belongs to the candidate:
        # it earns encouragement and never spends a follow-up. A short *answer*
        # is a different thing, and still earns the gentle re-ask below.
        silence = machine.advance(state, SilenceTimeout(at_ms=45_000))
        assert isinstance(silence.directive, SpeakNudge)
        assert silence.state.follow_ups_asked_here == 0

        transition = machine.advance(
            replace(state, elapsed_ms=70_000),
            AnswerReceived(text="Um, yeah.", at_ms=70_000),
        )

        assert isinstance(transition.directive, AskFollowUp)
        # Not the "you didn't mention rollback" probe — they said almost nothing.
        assert transition.directive.follow_up_id == "fu_short"


class TestTimeBudget:
    def test_optional_questions_are_shed_when_time_runs_short(self) -> None:
        machine = InterviewMachine(make_blueprint(total_minutes=15))
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=5_000)).state

        # Answer the first question with only ~4 minutes left in the slot.
        transition = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=660_000))

        assert isinstance(transition.directive, AskQuestion)
        # q2 is OPTIONAL and gets dropped; q3 is ESSENTIAL and survives.
        assert transition.directive.question_id == "q3"
        assert "q2" in transition.state.shed_question_ids

    def test_essential_questions_are_never_shed(self) -> None:
        machine = InterviewMachine(make_blueprint(total_minutes=15))
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=5_000)).state

        # Wildly over time: the essential question must still be asked.
        transition = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=890_000))

        assert isinstance(transition.directive, AskQuestion)
        assert transition.directive.question_id == "q3"

    def test_a_time_warning_is_given_once(self) -> None:
        machine = InterviewMachine(make_blueprint(total_minutes=15))
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=5_000)).state

        transition = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=700_000))

        assert transition.state.time_warning_given
        assert EventType.TIME_WARNING_GIVEN in [e for e, _ in transition.events]


class TestTermination:
    def test_abort_ends_immediately_with_its_reason(self) -> None:
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state

        transition = machine.advance(state, Abort(reason=EndReason.CANDIDATE_LEFT, at_ms=300_000))

        assert isinstance(transition.directive, EndInterview)
        assert transition.state.end_reason is EndReason.CANDIDATE_LEFT

    def test_state_is_restorable_for_reconnection(self) -> None:
        """A dropped candidate resumes from persisted state, not from scratch."""
        machine = InterviewMachine(make_blueprint())
        state = machine.advance(_consented(machine), Begin(at_ms=0)).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=10_000)).state
        mid = machine.advance(state, AnswerReceived(DETAILED_ANSWER, at_ms=120_000)).state

        # Simulate a process restart: rebuild the machine, reuse the state.
        rebuilt = InterviewMachine(make_blueprint())
        resumed = rebuilt.advance(mid, AnswerReceived(DETAILED_ANSWER, at_ms=240_000))

        assert resumed.state.asked_question_ids == (
            *mid.asked_question_ids,
            resumed.state.asked_question_ids[-1],
        )


class TestAQuestionIsHeldForItsMinimum:
    """From a real interview: question one was asked at 30s, abandoned at 55s
    with the candidate still gathering their thoughts, and their answer landed
    at 58s — recorded against question two. Two later questions got no answer
    at all. The minute after a question belongs to the candidate.
    """

    def _listening(self, machine: InterviewMachine, at_ms: int = 0) -> InterviewState:
        state = machine.initial_state()
        state = replace(state, consent_granted=True)
        state = machine.advance(state, Begin(at_ms=at_ms)).state
        return machine.advance(state, AgentFinishedSpeaking(at_ms=at_ms)).state

    def test_silence_never_moves_past_the_question(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = self._listening(machine)
        asked = state.current_question_id

        # Three silences, well inside the minimum.
        for elapsed in (12_000, 25_000, 40_000):
            state = machine.advance(
                replace(state, elapsed_ms=elapsed), SilenceTimeout(at_ms=elapsed)
            ).state

        assert state.current_question_id == asked

    def test_silence_offers_encouragement_rather_than_nothing(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = self._listening(machine)

        transition = machine.advance(
            replace(state, elapsed_ms=20_000), SilenceTimeout(at_ms=20_000)
        )

        assert isinstance(transition.directive, SpeakNudge)
        assert transition.directive.text in NUDGES
        assert transition.state.current_question_id == state.current_question_id

    def test_a_short_answer_inside_the_minimum_does_not_advance(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = self._listening(machine)
        asked = state.current_question_id

        # A first fragment at fifteen seconds — someone starting to speak.
        state = machine.advance(
            replace(state, elapsed_ms=15_000),
            AnswerReceived(text="So I chose that language", at_ms=15_000),
        ).state

        assert state.current_question_id == asked

    def test_asking_to_skip_moves_on_immediately(self) -> None:
        """The candidate's own choice is the one thing that overrides the floor."""
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = self._listening(machine)
        asked = state.current_question_id

        state = machine.advance(
            replace(state, elapsed_ms=10_000),
            AnswerReceived(text="can we skip this", at_ms=10_000, skipped=True),
        ).state

        assert state.current_question_id != asked

    def test_the_interview_moves_on_after_the_ceiling(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = self._listening(machine)
        asked = state.current_question_id

        past_ceiling = (MAX_QUESTION_SECONDS + 5) * 1000
        state = machine.advance(
            replace(state, elapsed_ms=past_ceiling, current_question_overran=True),
            AnswerReceived(text="I built the ingestion pipeline end to end.", at_ms=past_ceiling),
        ).state

        assert state.current_question_id != asked


class TestSilenceIsHandledNotPunished:
    """A silence is someone deciding where to start, not a failure to answer."""

    def _listening(self, machine: InterviewMachine) -> InterviewState:
        state = replace(machine.initial_state(), consent_granted=True)
        state = machine.advance(state, Begin(at_ms=0)).state
        return machine.advance(state, AgentFinishedSpeaking(at_ms=0)).state

    def _nudges(self, machine: InterviewMachine, state: InterviewState, count: int) -> list[str]:
        spoken: list[str] = []
        for i in range(count):
            at = 20_000 + i * 15_000
            transition = machine.advance(replace(state, elapsed_ms=at), SilenceTimeout(at_ms=at))
            state = transition.state
            if isinstance(transition.directive, SpeakNudge):
                spoken.append(transition.directive.text)
        return spoken

    def test_the_second_nudge_is_a_hint_from_the_question_itself(self) -> None:
        blueprint = make_blueprint(
            sections=[
                Section(
                    id="s1",
                    kind=SectionKind.COMPETENCY_PROBE,
                    title="Depth",
                    transition_in="Let's begin.",
                    questions=[
                        make_question(
                            qid="q1",
                            priority=Priority.ESSENTIAL,
                            signals=[("indexing", ["index"])],
                        )
                    ],
                )
            ]
        )
        machine = InterviewMachine(blueprint, require_consent=False)

        spoken = self._nudges(machine, self._listening(machine), 2)

        assert spoken[0] == NUDGE_PATIENCE
        # Specific to this question, not another stock phrase.
        assert spoken[1] != NUDGE_PATIENCE
        assert "start with" in spoken[1]

    def test_the_interviewer_eventually_stops_talking(self) -> None:
        """Filling someone's thinking time with encouragement is its own problem."""
        machine = InterviewMachine(make_blueprint(), require_consent=False)

        spoken = self._nudges(machine, self._listening(machine), 6)

        assert len(spoken) == MAX_NUDGES

    def test_the_last_word_offers_to_move_on_but_does_not(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = self._listening(machine)
        asked = state.current_question_id

        spoken = self._nudges(machine, state, 3)

        assert spoken[-1] == NUDGE_OFFER
        # Offered, never taken: the question is still the one on the table.
        after = machine.advance(replace(state, elapsed_ms=50_000), SilenceTimeout(at_ms=50_000))
        assert after.state.current_question_id == asked


class TestTheMinimumIsTheLastWord:
    """The floor was checked before the follow-up block, so whenever a follow-up
    was affordable but none actually matched, control fell through to advancing
    and the minimum was skipped. A real interview moved on after 20s, then 24s,
    then 7s — while the candidate was still talking.
    """

    def test_an_unmatched_follow_up_does_not_leak_into_advancing(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = machine.advance(
            replace(machine.initial_state(), consent_granted=True), Begin(at_ms=0)
        ).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=0)).state
        asked = state.current_question_id

        # First answer earns the one matching follow-up.
        state = machine.advance(
            replace(state, elapsed_ms=6_000),
            AnswerReceived(text="That is me, broadly speaking about it.", at_ms=6_000),
        ).state

        # Second answer: budget still allows a follow-up, but none is left that
        # fits. This is the exact hole.
        for at_ms in (24_000, 40_000, 55_000):
            transition = machine.advance(
                replace(state, elapsed_ms=at_ms),
                AnswerReceived(text="a slightly longer answer about the models", at_ms=at_ms),
            )
            state = transition.state
            assert state.current_question_id == asked, f"left the question after {at_ms / 1000}s"

    def test_it_does_advance_once_the_minimum_has_passed(self) -> None:
        machine = InterviewMachine(make_blueprint(), require_consent=False)
        state = machine.advance(
            replace(machine.initial_state(), consent_granted=True), Begin(at_ms=0)
        ).state
        state = machine.advance(state, AgentFinishedSpeaking(at_ms=0)).state
        asked = state.current_question_id

        past = (MIN_QUESTION_SECONDS + 5) * 1000
        # Skipped, so no follow-up is offered and the only question left is
        # whether the floor still holds. It should not: the time has been given.
        state = machine.advance(
            replace(state, elapsed_ms=past),
            AnswerReceived(
                text="I modelled it as a many to many through table.",
                at_ms=past,
                skipped=True,
            ),
        ).state

        assert state.current_question_id != asked
