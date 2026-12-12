"""The bridge between a voice session and the interview state machine.

The interviewer speaks only text that was written and reviewed during
preparation. No model composes dialogue while a candidate is listening.

That single constraint drove the choice of voice stack. OpenAI's realtime
speech-to-speech model reports ``supports_say = False``: you cannot hand it a
sentence and have it spoken verbatim, only prompt it and hope. So the live
session runs speech-to-text for listening and text-to-speech for speaking, with
**no LLM in the session at all** — LiveKit skips reply generation when ``llm``
is unset, which is exactly the behaviour we want. The consequences are all in
our favour:

* the candidate hears precisely the question a recruiter could audit
* the interview cannot hallucinate, improvise, or leak an unreviewed question
* there are no generation tokens during the interview, only STT and TTS
* speaking starts sooner, because nothing has to be generated first

What we give up is spontaneous rapport. We buy it back in preparation, where
every question, transition and follow-up is written in the candidate's own
context — which is also the only place a human can review it.

This module is I/O; all decisions belong to ``domain.state_machine``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from livekit.agents import AgentSession
from livekit.agents.voice.events import UserInputTranscribedEvent

from screening.core.config import settings
from screening.core.logging import get_logger
from screening.domain.state_machine import (
    MAX_QUESTION_SECONDS,
    MIN_QUESTION_SECONDS,
    Abort,
    AgentFinishedSpeaking,
    AnswerReceived,
    AskFollowUp,
    AskQuestion,
    Begin,
    ConsentDeclined,
    ConsentGranted,
    Directive,
    EndInterview,
    EndReason,
    InterviewMachine,
    InterviewState,
    Observation,
    Phase,
    QuestionTimeExpired,
    SilenceTimeout,
    SpeakClosing,
    SpeakIntroduction,
    SpeakNudge,
    Wait,
)
from screening.domain.time_budget import silence_allowance_seconds
from screening.llm.pricing import RealtimeUsage
from screening.realtime.channel import CandidateChannel, section_label
from screening.schemas.transcript import (
    EventType,
    InterviewEvent,
    Speaker,
    TranscriptTurn,
    TurnKind,
)

logger = get_logger(__name__)

# Spoken before anything else. Recording without explicit spoken consent is not
# negotiable, so this text is a constant rather than model output.
CONSENT_REQUEST = (
    "Before we start, I need your permission to record and transcribe this "
    "conversation so the hiring team can review it. Your answers are only used "
    "for this application. Is that okay with you?"
)
CONSENT_DECLINED_MESSAGE = (
    "That's completely fine, and thank you for telling me. I'll end the call "
    "here and someone from the team will follow up with you directly."
)
CONSENT_UNCLEAR_MESSAGE = (
    "Sorry, I didn't catch that clearly. To record this interview I need a yes "
    "or a no — is it okay for me to record?"
)
# Spoken when a candidate rejoins after a dropped connection. Naming the drop
# explicitly matters: someone who has just lost a call assumes they missed
# something, and re-asking without acknowledging it reads as the interviewer
# not having noticed.
RECONNECTED_MESSAGE = (
    "Welcome back — looks like we lost the connection there. No problem at all, "
    "we'll pick up where we left off. Let me ask that again."
)

_AFFIRMATIVE = frozenset(
    {"yes", "yeah", "yep", "yup", "sure", "okay", "ok", "fine", "agreed", "absolutely", "correct"}
)
_NEGATIVE = frozenset({"no", "nope", "nah", "don't", "dont", "not", "refuse", "decline"})

# How many times we re-ask for consent before giving up and ending the call.
MAX_CONSENT_ATTEMPTS = 3

# Ways a candidate says "I'm done with this one". Matched as phrases rather than
# words because "pass" and "skip" appear inside perfectly good answers — "we had
# to skip the migration" must not end the question.
_MOVE_ON_PHRASES = (
    "next question",
    "move on",
    "moving on",
    "skip this",
    "skip that",
    "skip it",
    "let's skip",
    "lets skip",
    "pass on this",
    "i'll pass",
    "ill pass",
    "i have nothing",
    "nothing to add",
    "that's all",
    "thats all",
    "that's it",
    "thats it",
    "i'm done",
    "im done",
    "no idea",
    "i don't know",
    "i dont know",
)


def wants_to_move_on(text: str) -> bool:
    """Whether the candidate has asked to leave this question.

    Deliberately phrase-based and deliberately narrow. A false positive cuts
    someone off mid-answer, which is the exact failure this whole module was
    changed to stop, so anything ambiguous is left to the timer instead.
    """
    lowered = " ".join(text.lower().split())
    return any(phrase in lowered for phrase in _MOVE_ON_PHRASES)


def interpret_consent(text: str) -> bool | None:
    """Classify a consent reply. ``None`` means unclear, so we ask again.

    Deliberately keyword-based rather than a model call: consent is a legal
    record, and a deterministic rule is one we can show someone. A negative
    word anywhere outweighs an affirmative one, so "yeah, no" is a refusal.
    """
    words = {word.strip(".,!?;:'\"") for word in text.lower().split()}
    if words & _NEGATIVE:
        return False
    if words & _AFFIRMATIVE:
        return True
    return None


class Clock:
    """Monotonic session clock in milliseconds since the interview began.

    ``offset_ms`` carries elapsed time across a reconnect. A resumed interview
    runs in a new process with a new monotonic origin, and without the offset
    the time budgeter would believe it had the full slot left and re-plan an
    interview that is already half over.
    """

    def __init__(self, offset_ms: int = 0) -> None:
        self._origin = time.monotonic()
        self._offset_ms = offset_ms

    def now_ms(self) -> int:
        return self._offset_ms + int((time.monotonic() - self._origin) * 1000)


@dataclass(slots=True)
class InterviewRecord:
    """Everything the post-interview pipeline needs, accumulated as we go."""

    turns: list[TranscriptTurn] = field(default_factory=list)
    events: list[InterviewEvent] = field(default_factory=list)
    consent_granted: bool = False
    end_reason: EndReason | None = None
    # What the live model cost. Set only on the conversational path, where a
    # single speech-to-speech session is the whole interview and outweighs
    # preparation and analysis put together. Without it the console showed one
    # interview at $0.88 when it had actually cost $2.19.
    live_usage: RealtimeUsage | None = None

    def add_turn(
        self,
        speaker: Speaker,
        kind: TurnKind,
        text: str,
        *,
        start_ms: int,
        end_ms: int,
        section_id: str | None = None,
        question_id: str | None = None,
        follow_up_id: str | None = None,
    ) -> None:
        self.turns.append(
            TranscriptTurn(
                speaker=speaker,
                kind=kind,
                text=text,
                start_ms=start_ms,
                end_ms=end_ms,
                section_id=section_id,
                question_id=question_id,
                follow_up_id=follow_up_id,
            )
        )

    @property
    def duration_ms(self) -> int:
        return max((turn.end_ms for turn in self.turns), default=0)


StatePersister = Callable[[InterviewState, InterviewRecord], Awaitable[None]]
# Called when the state machine emits RECORDING_STARTED, and never before. That
# event fires on consent, which is the only moment recording may legally begin.
RecordingStarter = Callable[[], Awaitable[None]]


class InterviewConductor:
    """Runs one interview: observations in, spoken directives out.

    Owns the loop, not the decisions. Every branch on interview content lives in
    the state machine; this class only turns directives into speech and speech
    into observations.
    """

    def __init__(
        self,
        *,
        machine: InterviewMachine,
        session: AgentSession[Any],
        interview_id: str,
        persist: StatePersister | None = None,
        clock: Clock | None = None,
        resume_from: tuple[InterviewState, InterviewRecord] | None = None,
        on_recording_start: RecordingStarter | None = None,
        channel: CandidateChannel | None = None,
        settle_seconds: float | None = None,
    ) -> None:
        self._machine = machine
        self._session = session
        self._interview_id = interview_id
        self._persist = persist
        self._on_recording_start = on_recording_start
        self._channel = channel

        self._resuming = resume_from is not None
        self._state, self._record = (
            resume_from if resume_from is not None else (machine.initial_state(), InterviewRecord())
        )
        self._clock = clock or Clock(offset_ms=self._state.elapsed_ms)
        self._observations: asyncio.Queue[Observation] = asyncio.Queue()
        self._silence_task: asyncio.Task[None] | None = None
        self._question_clock: asyncio.Task[None] | None = None
        self._settle_task: asyncio.Task[None] | None = None
        self._settle_seconds = (
            settle_seconds if settle_seconds is not None else settings.answer_settle_seconds
        )
        # Speech segments for the answer currently being given, joined into one
        # answer when the candidate stops talking. See _collect.
        self._answer_parts: list[str] = []
        self._finished = asyncio.Event()
        self._listening_since_ms = 0

    @property
    def record(self) -> InterviewRecord:
        return self._record

    @property
    def state(self) -> InterviewState:
        return self._state

    @property
    def elapsed_ms(self) -> int:
        """Session clock, for callers injecting an observation from outside."""
        return self._clock.now_ms()

    # --- wiring -------------------------------------------------------------

    def attach(self) -> None:
        """Subscribe to session events.

        Only final transcripts are forwarded. Interim results change as the
        candidate keeps talking, and acting on them would interrupt someone
        mid-sentence.
        """

        @self._session.on("user_input_transcribed")
        def _on_transcript(event: UserInputTranscribedEvent) -> None:
            if not event.is_final:
                return
            text = event.transcript.strip()
            if len(text.split()) < settings.min_transcript_words:
                # Filler noise. Let the silence watchdog decide instead.
                return
            self._collect(text)

    def _collect(self, text: str) -> None:
        """Add one speech segment to the answer in progress.

        Speech-to-text marks a transcript "final" at every pause, not at the end
        of an answer. Treating each one as a complete answer is what made the
        interviewer talk over people and skip ahead while they were still
        thinking: "So at KreoHealth —" would arrive as a finished reply.

        So segments accumulate, and the answer is only finished by
        ``_settle_watch`` once the candidate has actually stopped speaking, or
        by them asking to move on.
        """
        self._answer_parts.append(text)
        # They are demonstrably not silent, so the "are you still there?"
        # watchdog has nothing to watch. Without this, a long answer delivered
        # in several sentences trips the silence timeout partway through and is
        # recorded as a non-answer.
        if self._silence_task is not None and not self._silence_task.done():
            self._silence_task.cancel()
            self._silence_task = None
        self._restart_settle()

        if wants_to_move_on(text):
            # Taking "next question" as an answer would spend a follow-up
            # asking them to expand on the words "next question".
            logger.info("candidate_asked_to_move_on", interview_id=self._interview_id)
            self._finish_answer(skipped=True)

    def _restart_settle(self) -> None:
        if self._settle_task is not None and not self._settle_task.done():
            self._settle_task.cancel()
        self._settle_task = asyncio.create_task(self._settle_watch())

    async def _settle_watch(self) -> None:
        """Close the answer once the candidate has been quiet long enough."""
        try:
            await asyncio.sleep(self._settle_seconds)
        except asyncio.CancelledError:
            return
        self._finish_answer()

    def _finish_answer(self, *, skipped: bool = False) -> None:
        """Turn the accumulated speech into one answer and hand it to the machine."""
        if self._settle_task is not None and not self._settle_task.done():
            self._settle_task.cancel()
        self._settle_task = None

        parts = self._answer_parts
        self._answer_parts = []
        if not parts:
            return

        text = " ".join(parts)
        at_ms = self._clock.now_ms()
        self._record.add_turn(
            Speaker.CANDIDATE,
            TurnKind.ANSWER,
            text,
            # The answer began when the interviewer stopped talking, which is
            # what makes think-time measurable after the fact.
            start_ms=self._listening_since_ms,
            end_ms=at_ms,
            section_id=self._state.current_section_id,
            question_id=self._state.current_question_id,
        )
        self._observations.put_nowait(AnswerReceived(text=text, at_ms=at_ms, skipped=skipped))

    def observe(self, observation: Observation) -> None:
        """Inject an observation from outside, e.g. a recruiter abort."""
        self._observations.put_nowait(observation)

    async def wait_until_finished(self) -> None:
        await self._finished.wait()

    # --- main loop ----------------------------------------------------------

    async def run(self) -> InterviewRecord:
        try:
            if self._resuming:
                await self._resume()
            elif self._state.phase is Phase.AWAITING_CONSENT:
                if not await self._obtain_consent():
                    return self._record
            else:
                await self._apply(Begin(at_ms=self._clock.now_ms()))

            while not self._state.is_finished:
                observation = await self._observations.get()
                await self._apply(observation)
        except asyncio.CancelledError:
            # The candidate's connection dropped or the worker is shutting down.
            # Record it as an outcome rather than losing the interview silently.
            await self._apply(Abort(reason=EndReason.TECHNICAL_FAILURE, at_ms=self._clock.now_ms()))
            raise
        finally:
            self._cancel_silence_watch()
            self._finished.set()

        return self._record

    async def _resume(self) -> None:
        """Pick a restored interview back up where the connection dropped.

        The question is re-asked rather than merely waited on: the candidate
        almost certainly did not hear the end of it, and a silent interviewer
        after a reconnect looks like a second failure. Re-asking costs one
        question's worth of time, which the budgeter already accounts for
        because the clock carried across.
        """
        if self._state.is_finished:
            return

        # The design promises the candidate that "the gap is noted in the
        # transcript". These two events are what makes that true: without them
        # the report would show an unexplained silence and could read it as
        # hesitation. Recorded on resume rather than on drop, because the
        # process that saw the drop is gone by now.
        gap_ms = max(0, self._clock.now_ms() - self._state.elapsed_ms)
        self._record.events.append(
            InterviewEvent(
                type=EventType.CONNECTION_LOST,
                at_ms=self._state.elapsed_ms,
                section_id=self._state.current_section_id,
                question_id=self._state.current_question_id,
                detail={"gap_ms": gap_ms},
            )
        )
        self._record.events.append(
            InterviewEvent(
                type=EventType.CONNECTION_RESTORED,
                at_ms=self._clock.now_ms(),
                section_id=self._state.current_section_id,
                question_id=self._state.current_question_id,
                detail={"gap_ms": gap_ms},
            )
        )

        question = (
            self._machine.blueprint.question_by_id(self._state.current_question_id)
            if self._state.current_question_id
            else None
        )
        if question is None:
            # Dropped before the first question, or between them: let the
            # machine schedule whatever comes next.
            await self._apply(AgentFinishedSpeaking(at_ms=self._clock.now_ms()))
            return

        await self._speak(
            f"{RECONNECTED_MESSAGE} {question.text}",
            kind=TurnKind.QUESTION,
            section_id=self._state.current_section_id,
            question_id=question.id,
        )
        self._start_silence_watch()

    async def _apply(self, observation: Observation) -> None:
        transition = self._machine.advance(self._state, observation)
        self._state = transition.state

        for event_type, payload in transition.events:
            self._record.events.append(
                InterviewEvent(
                    type=event_type,
                    at_ms=self._state.elapsed_ms,
                    section_id=self._state.current_section_id,
                    question_id=self._state.current_question_id,
                    detail=dict(payload),
                )
            )
            # Driven off the machine's own event rather than off the consent
            # handler, so there is exactly one place recording can begin and it
            # is the same place the consent record is written.
            if event_type is EventType.RECORDING_STARTED and self._on_recording_start:
                await self._on_recording_start()

        if self._persist is not None:
            await self._persist(self._state, self._record)

        await self._execute(transition.directive)

    async def _execute(self, directive: Directive) -> None:
        match directive:
            case Wait():
                return

            case SpeakIntroduction(text=text):
                self._cancel_silence_watch()
                await self._speak(text, kind=TurnKind.INTRODUCTION)
                # The machine hands control back explicitly after the
                # introduction and the closing, so neither is cut short by a
                # stray transcript arriving mid-sentence.
                await self._apply(AgentFinishedSpeaking(at_ms=self._clock.now_ms()))

            case SpeakClosing(text=text):
                self._cancel_silence_watch()
                await self._speak(text, kind=TurnKind.CLOSING)
                await self._apply(AgentFinishedSpeaking(at_ms=self._clock.now_ms()))

            case AskQuestion(
                text=text, preamble=preamble, question_id=question_id, section_id=section_id
            ):
                # The screen is updated before the words are spoken, so a code
                # snippet is already there to read as the question is heard.
                await self._show_question(question_id)
                # Preamble and question are one utterance: two `say` calls would
                # leave an unnatural gap between the transition and the question.
                spoken = f"{preamble} {text}" if preamble else text
                await self._speak(
                    spoken,
                    kind=TurnKind.QUESTION,
                    section_id=section_id,
                    question_id=question_id,
                )
                self._start_silence_watch()

            case AskFollowUp(
                text=text, question_id=question_id, section_id=section_id, follow_up_id=follow_up_id
            ):
                # The snippet and the original question stay on screen; the
                # follow-up appears beneath them, the way a person narrows a
                # question rather than replacing it.
                await self._show_question(question_id, follow_up_text=text)
                await self._speak(
                    text,
                    kind=TurnKind.FOLLOW_UP,
                    section_id=section_id,
                    question_id=question_id,
                    follow_up_id=follow_up_id,
                )
                self._start_silence_watch()

            case SpeakNudge(text=text):
                # The question stays on screen and the clock keeps running on
                # it. Only the silence watch is restarted, so a second long
                # pause gets a second encouragement rather than silence.
                await self._speak(
                    text,
                    kind=TurnKind.CLARIFICATION,
                    section_id=self._state.current_section_id,
                    question_id=self._state.current_question_id,
                )

            case EndInterview(reason=reason):
                self._cancel_silence_watch()
                if self._channel is not None:
                    await self._channel.status("ended")
                self._record.end_reason = reason
                logger.info(
                    "interview_ended",
                    interview_id=self._interview_id,
                    reason=reason.value,
                    turns=len(self._record.turns),
                    elapsed_ms=self._state.elapsed_ms,
                )

    async def _show_question(self, question_id: str, *, follow_up_text: str | None = None) -> None:
        """Tell the screen what is being asked, right now and not before."""
        if self._channel is None:
            return
        question = self._machine.blueprint.question_by_id(question_id)
        if question is None:  # pragma: no cover - blueprint integrity is validated
            return
        sections = self._machine.blueprint.sections
        index = min(self._state.section_index, len(sections) - 1)
        await self._channel.section(
            section_index=index,
            section_title=section_label(sections[index].kind.value),
            total_sections=len(sections),
            remaining_seconds=self._machine.remaining_seconds(self._state),
        )
        await self._channel.display(follow_up_text or question.text)
        if question.snippet is not None:
            await self._channel.code(question.snippet)

    async def _speak(
        self,
        text: str,
        *,
        kind: TurnKind,
        section_id: str | None = None,
        question_id: str | None = None,
        follow_up_id: str | None = None,
    ) -> None:
        """Say exact text and wait for it to finish playing.

        Waiting matters twice over. The silence watchdog must not start counting
        while the interviewer is still talking, or a long question would be
        followed instantly by a nudge to answer. And the candidate's answer is
        timed from the moment the interviewer stops.
        """
        started_ms = self._clock.now_ms()
        if self._channel is not None:
            # Before playout, not after: a caption that arrives once the
            # sentence has finished is useless to the person relying on it.
            await self._channel.spoken(text)
            await self._channel.presence("speaking")

        # Never interruptible. With interruptions on, any sound from the
        # candidate — a cough, the tail of their previous sentence, "mm" —
        # truncated the question mid-way. The caption showed the whole thing
        # because it is sent before playout, so the screen and the audio
        # disagreed and the candidate answered half a question they had heard.
        # Anyone who missed it has "Say that again", which is deliberate rather
        # than accidental.
        handle = self._session.say(text, allow_interruptions=False)
        await handle.wait_for_playout()
        finished_ms = self._clock.now_ms()
        self._listening_since_ms = finished_ms

        if self._channel is not None:
            await self._channel.presence("listening")

        self._record.add_turn(
            Speaker.INTERVIEWER,
            kind,
            text,
            start_ms=started_ms,
            end_ms=finished_ms,
            section_id=section_id,
            question_id=question_id,
            follow_up_id=follow_up_id,
        )

    # --- silence ------------------------------------------------------------

    def _start_silence_watch(self) -> None:
        self._cancel_silence_watch()
        self._silence_task = asyncio.create_task(self._silence_watch())
        self._question_clock = asyncio.create_task(self._question_budget_watch())

    async def _question_budget_watch(self) -> None:
        """Mark the question overrun when its budget elapses.

        Fires once and says nothing. The candidate keeps talking for as long as
        they want; all this does is stop the interview reaching for another
        follow-up on a question that is already late.
        """
        question = (
            self._machine.blueprint.question_by_id(self._state.current_question_id)
            if self._state.current_question_id
            else None
        )
        if question is None:
            return
        # Clamped to the one-topic window. A blueprint occasionally budgets four
        # minutes for a single question, which is longer than anyone wants to
        # spend on one topic in a screening call.
        budget = min(max(question.target_seconds, MIN_QUESTION_SECONDS), MAX_QUESTION_SECONDS)
        try:
            await asyncio.sleep(budget)
        except asyncio.CancelledError:
            return
        self._observations.put_nowait(QuestionTimeExpired(at_ms=self._clock.now_ms()))

    def _cancel_silence_watch(self) -> None:
        for task in (self._silence_task, self._question_clock, self._settle_task):
            if task is not None and not task.done():
                task.cancel()
        self._silence_task = None
        self._question_clock = None
        self._settle_task = None
        # Anything half-said before the interviewer started talking belongs to
        # the question that has just closed, not the one about to be asked.
        self._answer_parts = []

    async def _silence_watch(self) -> None:
        """Nudge a candidate who has gone quiet.

        A dropped answer is indistinguishable from a candidate thinking, so this
        is generous by design; the machine then treats the timeout as a
        non-answer and offers one gentle re-ask rather than a probing follow-up.

        The allowance widens when the question carries code, because the watchdog
        starts the instant the interviewer stops talking — which is the instant
        the candidate starts reading.
        """
        question = (
            self._machine.blueprint.question_by_id(self._state.current_question_id)
            if self._state.current_question_id
            else None
        )
        try:
            await asyncio.sleep(
                silence_allowance_seconds(question, settings.silence_timeout_seconds)
            )
        except asyncio.CancelledError:
            return
        # Nothing said yet. The state machine will not leave the question before
        # its minimum, so this can only produce a gentle re-ask or nothing at
        # all — and it is re-armed either way, because someone who has not
        # started speaking after twelve seconds has often not started after
        # thirty, and should not then be met with permanent silence.
        self._observations.put_nowait(SilenceTimeout(at_ms=self._clock.now_ms()))
        self._silence_task = asyncio.create_task(self._silence_watch())

    # --- consent ------------------------------------------------------------

    async def _obtain_consent(self) -> bool:
        """Ask for recording consent before anything else happens.

        Returns False if the interview must not proceed. Nothing is recorded to
        the transcript before this succeeds, beyond the consent exchange itself.
        """
        for attempt in range(1, MAX_CONSENT_ATTEMPTS + 1):
            prompt = CONSENT_REQUEST if attempt == 1 else CONSENT_UNCLEAR_MESSAGE
            await self._speak(prompt, kind=TurnKind.CLARIFICATION)

            try:
                reply = await asyncio.wait_for(
                    self._observations.get(), timeout=settings.silence_timeout_seconds * 2
                )
            except TimeoutError:
                continue

            if isinstance(reply, Abort):
                await self._apply(reply)
                return False
            if not isinstance(reply, AnswerReceived):
                continue

            decision = interpret_consent(reply.text)
            logger.info(
                "consent_reply",
                interview_id=self._interview_id,
                attempt=attempt,
                decision="unclear" if decision is None else str(decision).lower(),
            )

            if decision is True:
                self._record.consent_granted = True
                await self._apply(ConsentGranted(at_ms=self._clock.now_ms()))
                await self._apply(Begin(at_ms=self._clock.now_ms()))
                return True
            if decision is False:
                await self._speak(CONSENT_DECLINED_MESSAGE, kind=TurnKind.CLOSING)
                await self._apply(ConsentDeclined(at_ms=self._clock.now_ms()))
                return False

        # Three unclear replies: end politely rather than record without a
        # clear yes.
        await self._speak(CONSENT_DECLINED_MESSAGE, kind=TurnKind.CLOSING)
        await self._apply(ConsentDeclined(at_ms=self._clock.now_ms()))
        return False


__all__ = [
    "CONSENT_REQUEST",
    "MAX_CONSENT_ATTEMPTS",
    "Clock",
    "InterviewConductor",
    "InterviewRecord",
    "interpret_consent",
]
