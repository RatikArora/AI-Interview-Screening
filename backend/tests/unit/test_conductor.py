"""Tests for the live-interview bridge.

A fake session stands in for LiveKit. What matters is the order of spoken text,
that consent is handled correctly, and that nothing unscripted is ever said —
none of which needs a real room or a real voice.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from screening.domain.state_machine import (
    MIN_QUESTION_SECONDS,
    Abort,
    EndReason,
    InterviewMachine,
)
from screening.realtime.session import (
    CONSENT_REQUEST,
    Clock,
    InterviewConductor,
    interpret_consent,
)
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.transcript import Speaker, TurnKind
from tests.factories import make_blueprint

ANSWER = (
    "I owned the migration end to end, and I chose dual-write because it let us "
    "roll back cleanly if invoice totals diverged."
)

# Short enough that the suite does not wait on real pauses, long enough that
# the settle timer is genuinely exercised rather than bypassed.
SETTLE_SECONDS = 0.02


class FakeHandle:
    async def wait_for_playout(self) -> None:
        return None


@dataclass
class FakeSession:
    """Records what was said, and never generates anything of its own."""

    spoken: list[str] = field(default_factory=list)
    handlers: dict[str, Any] = field(default_factory=dict)

    def say(self, text: str, **_: Any) -> FakeHandle:
        self.spoken.append(text)
        return FakeHandle()

    def on(self, event: str) -> Any:
        def register(func: Any) -> Any:
            self.handlers[event] = func
            return func

        return register


@dataclass
class Transcribed:
    """Stand-in for UserInputTranscribedEvent."""

    transcript: str
    is_final: bool = True


class FixedClock(Clock):
    """Deterministic time, so assertions never depend on how fast tests run.

    ``jump`` exists because a question is now held for a minimum number of real
    seconds, and a test that wants to see the interview move on has to let that
    time pass without actually waiting for it.
    """

    def __init__(self) -> None:
        self._ms = 0

    def now_ms(self) -> int:
        self._ms += 1000
        return self._ms

    def jump(self, seconds: int) -> None:
        self._ms += seconds * 1000


@dataclass
class Harness:
    conductor: InterviewConductor
    session: FakeSession
    blueprint: InterviewBlueprint
    task: asyncio.Task[Any]

    async def settle(self) -> None:
        """Let the conductor work through its queue."""
        for _ in range(20):
            await asyncio.sleep(0)

    def transcribe(self, text: str) -> None:
        """Feed one final transcript through the real event path.

        This is a speech *segment*, not an answer. Speech-to-text emits one at
        every pause, and the conductor deliberately waits to see whether more
        is coming — so on its own this changes nothing.
        """
        self.session.handlers["user_input_transcribed"](Transcribed(text))

    async def answer(self, *segments: str) -> None:
        """Say something and then stop talking, which is what ends a turn."""
        for segment in segments:
            self.transcribe(segment)
        await self.pause()

    def fast_forward(self, seconds: int) -> None:
        """Let the current question's minimum elapse."""
        clock = self.conductor._clock
        assert isinstance(clock, FixedClock)
        clock.jump(seconds)

    async def pause(self) -> None:
        """Wait out the settle window, as a candidate who has finished does."""
        await asyncio.sleep(SETTLE_SECONDS * 3)
        await self.settle()

    async def stop(self) -> Any:
        self.conductor.observe(Abort(reason=EndReason.ABORTED_BY_RECRUITER, at_ms=999_999))
        return await self.task


async def start(*, require_consent: bool = True) -> Harness:
    blueprint = make_blueprint()
    session = FakeSession()
    conductor = InterviewConductor(
        machine=InterviewMachine(blueprint, require_consent=require_consent),
        session=session,  # type: ignore[arg-type]
        interview_id="int_test",
        clock=FixedClock(),
        settle_seconds=SETTLE_SECONDS,
    )
    conductor.attach()
    harness = Harness(
        conductor=conductor,
        session=session,
        blueprint=blueprint,
        task=asyncio.create_task(conductor.run()),
    )
    await harness.settle()
    return harness


# --- consent ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("yes that's fine", True),
        ("Yeah, go ahead", True),
        ("sure", True),
        ("no, I'd rather not", False),
        ("no", False),
        # A negative anywhere outweighs an affirmative: this is a refusal.
        ("yeah, no, please don't record", False),
        ("what do you mean by that", None),
        ("", None),
    ],
)
def test_consent_is_interpreted_deterministically(reply: str, expected: bool | None) -> None:
    assert interpret_consent(reply) is expected


async def test_consent_is_requested_before_anything_else() -> None:
    harness = await start()

    assert harness.session.spoken == [CONSENT_REQUEST]

    await harness.answer("yes, that's fine")
    await harness.stop()

    assert harness.conductor.record.consent_granted is True


async def test_declining_consent_ends_the_interview_without_questions() -> None:
    harness = await start()

    harness.transcribe("no, please don't record this")
    record = await harness.task

    assert record.consent_granted is False
    assert record.end_reason is EndReason.CONSENT_DECLINED
    assert not any(turn.kind is TurnKind.QUESTION for turn in record.turns)


async def test_consent_is_reasked_when_the_reply_is_unclear() -> None:
    harness = await start()

    await harness.answer("sorry, what was that")
    await harness.answer("yes go ahead")
    await harness.stop()

    assert harness.conductor.record.consent_granted is True
    assert harness.session.spoken[0] == CONSENT_REQUEST
    assert "yes or a no" in harness.session.spoken[1]


# --- conducting -------------------------------------------------------------


async def test_the_introduction_precedes_the_first_question() -> None:
    harness = await start(require_consent=False)

    assert harness.session.spoken[0] == harness.blueprint.introduction
    assert len(harness.session.spoken) >= 2
    await harness.stop()


async def test_every_spoken_word_comes_from_the_blueprint() -> None:
    """The property the whole architecture exists to guarantee.

    Asserted directly rather than inferred from the absence of an LLM, because
    "the interviewer cannot go off-script" is the claim we make to candidates.
    """
    harness = await start(require_consent=False)

    for _ in range(6):
        await harness.answer(ANSWER)

    record = await harness.stop()

    allowed = {harness.blueprint.introduction, harness.blueprint.closing}
    for section in harness.blueprint.sections:
        for question in section.questions:
            allowed.add(question.text)
            if section.transition_in:
                allowed.add(f"{section.transition_in} {question.text}")
            for follow_up in question.follow_ups:
                allowed.add(follow_up.text)

    interviewer_turns = [t for t in record.turns if t.speaker is Speaker.INTERVIEWER]
    assert interviewer_turns
    for turn in interviewer_turns:
        # A time warning is prepended to a preamble, so allow a suffix match.
        assert any(turn.text.endswith(candidate) for candidate in allowed), turn.text


async def test_answers_are_attributed_to_the_question_that_prompted_them() -> None:
    harness = await start(require_consent=False)

    await harness.answer(ANSWER)
    record = await harness.stop()

    answers = [t for t in record.turns if t.speaker is Speaker.CANDIDATE]
    assert answers
    assert all(turn.question_id is not None for turn in answers)
    assert all(turn.kind is TurnKind.ANSWER for turn in answers)


async def test_filler_noise_is_not_treated_as_an_answer() -> None:
    harness = await start(require_consent=False)
    spoken_before = len(harness.session.spoken)

    await harness.answer("mm")

    assert len(harness.session.spoken) == spoken_before
    await harness.stop()


async def test_interim_transcripts_are_ignored() -> None:
    """Acting on interim results would interrupt a candidate mid-sentence."""
    harness = await start(require_consent=False)
    spoken_before = len(harness.session.spoken)

    harness.session.handlers["user_input_transcribed"](Transcribed(ANSWER, is_final=False))
    await harness.settle()

    assert len(harness.session.spoken) == spoken_before
    await harness.stop()


async def test_an_answer_is_timed_from_when_the_interviewer_stopped_talking() -> None:
    harness = await start(require_consent=False)

    await harness.answer(ANSWER)
    record = await harness.stop()

    question = next(t for t in record.turns if t.kind is TurnKind.QUESTION)
    answer = next(t for t in record.turns if t.speaker is Speaker.CANDIDATE)
    assert answer.start_ms == question.end_ms


# --- waiting for the candidate ----------------------------------------------
#
# These exist because a real interview went wrong in exactly this way: the
# interviewer moved on while the candidate was still mid-sentence. Speech-to-
# text marks a transcript final at every pause, and each one used to be treated
# as a finished answer.


async def test_a_pause_mid_answer_does_not_move_the_interview_on() -> None:
    harness = await start(require_consent=False)
    spoken_before = len(harness.session.spoken)

    # One breath in the middle of a thought. The interviewer must stay silent.
    harness.transcribe("So at Acme I owned the billing migration,")
    await harness.settle()

    assert len(harness.session.spoken) == spoken_before
    await harness.stop()


async def test_segments_spoken_across_pauses_become_one_answer() -> None:
    harness = await start(require_consent=False)

    await harness.answer(
        "So at Acme I owned the billing migration,",
        "and we went with dual-write",
        "because it let us roll back cleanly.",
    )
    record = await harness.stop()

    answers = [t for t in record.turns if t.speaker is Speaker.CANDIDATE]
    assert len(answers) == 1
    assert "dual-write" in answers[0].text
    assert "roll back cleanly" in answers[0].text


async def test_the_interviewer_speaks_once_the_candidate_stops() -> None:
    """A finished answer is acted on — with a follow-up while the question still
    has time on it, or the next question once it does not. What must not happen
    is silence.
    """
    harness = await start(require_consent=False)
    spoken_before = len(harness.session.spoken)

    harness.fast_forward(MIN_QUESTION_SECONDS + 5)
    await harness.answer(ANSWER)

    assert len(harness.session.spoken) > spoken_before
    await harness.stop()


async def test_asking_to_move_on_skips_the_follow_up() -> None:
    """ "I don't know" is an answer. Probing it is the interviewer not listening."""
    harness = await start(require_consent=False)
    asked_before = list(harness.session.spoken)

    harness.transcribe("honestly I don't know that one, next question")
    await harness.settle()
    record = await harness.stop()

    # It moved on immediately, without waiting out the settle window...
    assert len(harness.session.spoken) > len(asked_before)
    # ...and what it said next was not a follow-up on the same question.
    follow_ups = {
        follow_up.text
        for section in harness.blueprint.sections
        for question in section.questions
        for follow_up in question.follow_ups
    }
    assert harness.session.spoken[len(asked_before)] not in follow_ups
    assert any("don't know" in t.text for t in record.turns if t.speaker is Speaker.CANDIDATE)
