"""Running one interview as an actual conversation.

The scripted path (``realtime/session.py``) turns a blueprint into speech and
listens for observations. This one hands the blueprint to a speech-to-speech
model as a brief and lets it talk, while ``domain.supervisor`` holds it to the
topics and the clock.

What survives from the scripted design, because it is what the product promises:

* every prepared question is put to the candidate, once, in order
* no subject is opened that preparation did not choose and a human did not see
* the interview ends on time, and nothing new is opened in its last moments
* the transcript is stored the same way, so analysis is unchanged

What changes is that the interviewer can now hear a pause for what it is, take
"can we skip this" as the answer it is, say "that's the part I wanted", and
answer a question instead of talking past it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from livekit.agents import AgentSession, JobContext, RoomInputOptions, inference
from livekit.agents.voice.events import ConversationItemAddedEvent, SessionUsageUpdatedEvent
from livekit.agents.voice.turn import (
    EndpointingOptions,
    InterruptionOptions,
    TurnHandlingOptions,
)
from livekit.plugins import openai
from openai.types.realtime.audio_transcription import AudioTranscription

from screening.core.config import settings
from screening.core.logging import get_logger
from screening.domain.state_machine import EndReason
from screening.domain.supervisor import Supervisor, Topic
from screening.llm.pricing import RealtimeUsage
from screening.realtime import speech
from screening.realtime.channel import CandidateChannel, Inbound, parse_inbound, section_label
from screening.realtime.interviewer import Interviewer, build_instructions
from screening.realtime.session import Clock, InterviewRecord
from screening.realtime.silence import INSTRUCTIONS, SilenceWatch
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.profile import RoleSpec
from screening.schemas.transcript import EventType, InterviewEvent, Speaker, TurnKind
from screening.services.issues import classify_provider_error, record_issue

logger = get_logger(__name__)

# Turn-taking is decided CLIENT-side, and that is a deliberate reversal.
#
# It used to be OpenAI's own `semantic_vad`, which judges "does this sound
# finished?" and was a real improvement on a fixed silence timer (a 12-second
# max endpointing delay had produced a median 12.9s gap before the interviewer
# replied). What it cost, though, was the interviewer's sentences.
#
# With the realtime model owning turn detection, livekit-agents calls
# `.interrupt()` unconditionally on every `input_speech_started` event the model
# raises — `agent_activity.py:_on_input_speech_started`. Not gated on
# `interrupt_response=False` (that only stops OpenAI cancelling its own
# response), not gated on `min_duration` (that gates the VAD path only), and not
# recoverable: the false-interruption resume that would replay the cut sentence
# needs `_paused_speech`, which is only ever set on the VAD/STT paths that a
# realtime-only session never wires up. So a slammed door, an AC compressor, or
# 200ms of "mm" mis-transcribed as "Ja" truncated the interviewer mid-clause and
# it never resumed. Real transcripts are full of the wreckage — turns that are
# just "What was", "Interesting approach. How", and a greeting that died on
# "This should" before the interview had properly begun.
#
# Passing `turn_detection=None` to the RealtimeModel reports
# `capabilities.turn_detection = False`, and that one flag moves the whole
# interruption apparatus onto the client path, where it is actually governable.
# Turn-taking is not thereby downgraded to a silence timer: the end-of-turn
# model below is an ML detector and runs in-process.
#
# Interruptions stay ENABLED, which is the opposite of the obvious fix and the
# important part. Switching them off does stop the truncation, but
# `agent_activity.py:2433` then *discards* any user turn that completes while the
# interviewer is still speaking — "skipping reply to user input" — so a candidate
# who answers over the tail of a question gets silence back. Trading truncated
# questions for dropped answers is not a trade.
#
# Left on, and now on the client path, three gates that were all previously
# unreachable come alive:
#   * `min_duration` — VAD-measured *speech*, so a door or a compressor never
#     qualifies, and neither does a 200ms "mm" (agent_activity.py:2133).
#   * pause-then-resume — a suspected false interruption pauses playback instead
#     of killing it, and `false_interruption_timeout` seconds later, if no real
#     transcript materialised, the interviewer picks its sentence back up
#     (agent_activity.py:2037-2050). This is the path that needs
#     `output.audio.can_pause`, which a LiveKit room output has.
#   * a genuine interruption still works, because the candidate is allowed to
#     want the floor.
INTERRUPTION: InterruptionOptions = {
    # Above the 0.5 default: a candidate's real interjection runs longer than
    # this, while the throat-clear and the "mm-hm" that were killing sentences
    # do not.
    # Lowered from 0.7: when the candidate starts talking, the interviewer
    # should go quiet quickly. A false trigger (a cough, a door) is no longer
    # costly because playback pauses and resumes rather than being cut.
    "min_duration": 0.5,
    "resume_false_interruption": True,
    "false_interruption_timeout": 2.0,
}
# Deliberately not using `mode: "adaptive"` / `inference.AdaptiveInterruptionDetector`,
# which classifies overlap as backchannel-vs-interruption properly. It opens a
# websocket to LiveKit's inference service per session and judges on a 0.7s
# timeout, so it buys accuracy at the price of a network dependency inside every
# turn. The local gates above are enough for the failure we actually saw; this is
# the upgrade path if candidates start interrupting for real and being ignored.

# Tunable on purpose — a real room, a real mic and a real speaker are not the
# ideal ones. Raise `max_delay` if candidates are being cut off while thinking;
# lower it if the interviewer feels slow to come back.
#
# Generous on purpose: a candidate thinking aloud pauses mid-answer, and a slow
# speaker should never be talked over. min_delay is the wait even when the
# end-of-turn model is confident; max_delay is the ceiling when it is unsure.
ENDPOINTING: EndpointingOptions = {"min_delay": 0.8, "max_delay": 6.0}
# The pipeline voices add transcription and synthesis to every turn, so an
# unsure end of turn may not also cost six seconds.
PIPELINE_ENDPOINTING: EndpointingOptions = {"min_delay": 0.6, "max_delay": 3.0}

# A cap on how long we will wait for the goodbye to finish playing, not a
# schedule. Only reached if the model keeps generating after it said it was done.
GOODBYE_DRAIN_SECONDS = 30.0
SESSION_CLOSE_SECONDS = 10.0

# Provider failures no retry can fix within an interview.
FATAL_PROVIDER_ERRORS = frozenset({"provider_out_of_credit", "provider_key_invalid"})

# How long a candidate may be gone before the interview is ended as left. Long
# enough to ride out a dropped Wi-Fi connection, short enough that the report
# is not held up.
CANDIDATE_LEFT_GRACE_SECONDS = 30.0


_FOCUS_EVENTS = {
    Inbound.FOCUS_LOST: EventType.FOCUS_LOST,
    Inbound.FOCUS_RETURNED: EventType.FOCUS_RETURNED,
}


def _usage_of(model_usage: Any) -> RealtimeUsage:
    """Read one model's token counts off the SDK's usage report.

    Every field is read defensively: an SDK that drops or renames one should cost
    us an under-count on that dimension, not a crashed interview at the very
    moment its transcript is about to be written.
    """

    def count(name: str) -> int:
        return int(getattr(model_usage, name, 0) or 0)

    return RealtimeUsage(
        model=str(getattr(model_usage, "model", None) or settings.realtime_model),
        input_audio_tokens=count("input_audio_tokens"),
        input_cached_audio_tokens=count("input_cached_audio_tokens"),
        input_text_tokens=count("input_text_tokens"),
        input_cached_text_tokens=count("input_cached_text_tokens"),
        output_audio_tokens=count("output_audio_tokens"),
        output_text_tokens=count("output_text_tokens"),
    )


def build_session(userdata: dict[str, Any]) -> AgentSession[Any]:
    """The interview's voice session: see realtime/speech.py for the choice."""
    if speech.is_pipeline():
        return speech.build_pipeline_session(
            userdata,
            turn_handling=TurnHandlingOptions(
                interruption=INTERRUPTION,
                endpointing=PIPELINE_ENDPOINTING,
                turn_detection=inference.TurnDetector(),
            ),
        )
    return build_realtime_session(userdata["vad"])


def build_realtime_session(vad: Any) -> AgentSession[Any]:
    """A speech-to-speech session — one model hearing and speaking.

    ``vad`` is the prewarmed Silero detector from the job process. Turn-taking is
    ours now rather than the model's (see INTERRUPTION and ENDPOINTING), and it is
    not optional: without a voice activity detector nothing would ever commit a
    turn, because a speech-to-speech session has no STT to fall back on and the
    interviewer would simply never reply.
    """
    return AgentSession(
        # The point of moving turn detection client-side: the interruption gates
        # and the pause-then-resume recovery only exist on this path. See
        # INTERRUPTION above for why they stay enabled rather than switched off.
        turn_handling=TurnHandlingOptions(
            interruption=INTERRUPTION,
            endpointing=ENDPOINTING,
            # An end-of-turn model, not a silence timer — it judges whether the
            # candidate has actually finished a thought, which is the quality the
            # server-side semantic detector was providing. Runs in-process via the
            # bundled local inference build, so it adds no network hop to a turn,
            # and it carries per-language thresholds for both languages this
            # interview runs in (en 0.36, hi 0.305) rather than scoring Hinglish
            # as though it were English.
            turn_detection=inference.TurnDetector(),
        ),
        vad=vad,
        llm=openai.realtime.RealtimeModel(
            model=settings.realtime_model,
            voice=settings.tts_voice,
            api_key=settings.openai_api_key.get_secret_value(),
            # None, explicitly: this reports `capabilities.turn_detection = False`,
            # which is what hands turn-taking — and with it the whole governable
            # interruption path above — to the client. Omitting the argument is
            # NOT the same thing: it installs the plugin's default server-side
            # detector and puts the ungated truncation straight back.
            turn_detection=None,
            # Belt and braces in front of the interruption gates: keep the room —
            # an AC, a door — out of what the model hears in the first place.
            # "far_field" rather than "near_field" because a candidate is on a
            # laptop's built-in mic across a room, not a close-talking headset.
            input_audio_noise_reduction="far_field",
            # Two languages, not one. Pinning to "en" stopped the drift through
            # Portuguese and Japanese, but it also mis-transcribed every
            # candidate who code-switched — and in India most of them do.
            # "haan, basically maine ye rewrite kiya" came back as mangled
            # English, which then went into the transcript the report is
            # written from. Naming both keeps the noise-drift shut (it is the
            # candidate set that was too wide, never the fact of listing one)
            # while letting Hinglish through as itself.
            input_audio_transcription=AudioTranscription(
                model=settings.realtime_transcribe_model,
                languages=list(settings.interview_languages),
            ),
        ),
    )


async def conduct(
    context: JobContext,
    *,
    interview_id: str,
    blueprint: InterviewBlueprint,
    role: RoleSpec,
    job_description: str,
    candidate_name: str,
    recruiter_notes: str | None = None,
    on_recording_start: Any,
    consent_already_granted: bool,
    record: InterviewRecord | None = None,
    on_turn: Callable[[InterviewRecord], Awaitable[None]] | None = None,
) -> InterviewRecord:
    """Run the interview and return everything the analysis pipeline needs.

    Pass ``record`` to keep a handle on the conversation if this is cancelled
    mid-call; ``on_turn`` is awaited in the background after every turn.
    """
    clock = Clock()
    if record is None:
        record = InterviewRecord(consent_granted=consent_already_granted)
    else:
        record.consent_granted = record.consent_granted or consent_already_granted
    supervisor = Supervisor(blueprint=blueprint)
    channel = CandidateChannel(context.room)
    finished = asyncio.Event()
    # Presence updates are fire-and-forget, but an un-referenced task can be
    # garbage collected mid-flight; holding them keeps the screen honest.
    presence_tasks: set[asyncio.Task[None]] = set()
    # Question ids whose first-word moment is already recorded.
    answered: set[str] = set()

    async def show_topic(topic: Topic) -> None:
        """Record that a topic was reached, and move the screen's heading on.

        Deliberately does not put any question text up. The interviewer phrases
        each one itself and pushes its own wording through `show_on_screen`;
        pushing preparation's here is what left one question on the screen while
        a different one was being asked aloud.
        """
        question = blueprint.question_by_id(topic.question_id)
        if question is None:  # pragma: no cover - blueprint integrity is validated
            return
        record.events.append(
            InterviewEvent(
                type=EventType.QUESTION_ASKED,
                at_ms=clock.now_ms(),
                section_id=topic.section_id,
                question_id=topic.question_id,
                detail={"question_id": topic.question_id},
            )
        )
        # Only the section heading and progress. What the candidate reads is
        # whatever the interviewer chooses to put there, through `show_on_screen`
        # — pushing preparation's wording here is what put one question on the
        # screen while a different one was being asked aloud.
        #
        # Spawned rather than awaited: this runs inside the `next_topic` tool
        # call, and every millisecond spent here is dead air before the
        # interviewer can open its mouth. The heading is a progress indicator —
        # nothing downstream reads it back — so it does not belong on the
        # critical path of a turn.
        task = asyncio.create_task(
            channel.section(
                section_index=topic.section_index,
                section_title=section_label(blueprint.sections[topic.section_index].kind.value),
                total_sections=topic.total_sections,
                remaining_seconds=supervisor.remaining_seconds(clock.now_ms() // 1000),
            )
        )
        presence_tasks.add(task)
        task.add_done_callback(presence_tasks.discard)

    async def show_code(snippet_id: str) -> None:
        for section in blueprint.sections:
            for question in section.questions:
                if question.snippet is not None and question.snippet.id == snippet_id:
                    await channel.code(question.snippet)
                    return

    async def finish(reason: str) -> None:
        # Deliberately does not end the candidate's screen. The model emits this
        # tool call in the same turn as the goodbye it is still speaking, so
        # ending here flipped them to the thank-you page mid-sentence. The
        # screen is closed after the audio has drained, below.
        record.end_reason = EndReason.COMPLETED
        logger.info("conversation_finished", reason=reason[:160])
        finished.set()

    session = build_session(context.proc.userdata)

    async def ask_unspoken_topic(brief: str) -> None:
        session.generate_reply(
            instructions=(
                "Briefly acknowledge their last answer, then ask this topic. It is "
                "already recorded, so do not call next_topic:\n" + brief
            )
        )

    agent = Interviewer(
        on_unspoken_topic=ask_unspoken_topic,
        instructions=build_instructions(
            blueprint,
            role,
            job_description=job_description,
            candidate_name=candidate_name,
            recruiter_notes=recruiter_notes,
        ),
        supervisor=supervisor,
        elapsed_seconds=lambda: clock.now_ms() // 1000,
        on_topic=show_topic,
        on_finish=finish,
        on_display=channel.display,
        on_code=show_code,
        snippets={
            s.id: s
            for sec in blueprint.sections
            for q in sec.questions
            if (s := q.snippet) is not None
        },
    )

    silence = SilenceWatch(time.monotonic())

    def _track(coro: Any) -> None:
        task = asyncio.create_task(coro)
        presence_tasks.add(task)
        task.add_done_callback(presence_tasks.discard)

    reported_errors: set[str] = set()

    @session.on("error")
    def _on_session_error(event: Any) -> None:
        # Model and pipeline errors the SDK recovers from, such as a reply that
        # timed out. Each one is dead air for the candidate, so it is tracked,
        # once per kind: a failing provider raised 650 of these in 8 minutes.
        error = getattr(event, "error", event)
        message = str(error)
        logger.warning("agent_error", error=message[:300])
        kind = classify_provider_error(message)
        if kind in FATAL_PROVIDER_ERRORS:
            # Retrying cannot help: end now and save what was said, rather than
            # leave the candidate in a silent room until the hard timeout.
            if kind not in reported_errors:
                reported_errors.add(kind)
                _track(record_issue(kind, message, source="agent", interview_id=interview_id))
            if not finished.is_set():
                record.end_reason = EndReason.TECHNICAL_FAILURE
                logger.error("conversation_ended_by_provider", kind=kind)
                finished.set()
            return
        silence.model_failed(time.monotonic())
        if "agent_error" in reported_errors:
            return
        reported_errors.add("agent_error")
        _track(
            record_issue(
                "agent_error",
                message,
                severity="error" if not getattr(error, "recoverable", True) else "warning",
                source="agent",
                interview_id=interview_id,
            )
        )

    @session.on("conversation_item_added")
    def _on_item(event: ConversationItemAddedEvent) -> None:
        # Both sides of the conversation, as the model actually heard and said
        # them. The report cites these ids, so they have to be the real thing
        # rather than the prepared text we hoped would be spoken.
        text = (getattr(event.item, "text_content", None) or "").strip()
        if not text:
            return
        is_candidate = str(getattr(event.item, "role", "")) == "user"
        if is_candidate:
            agent.candidate_spoke()
        topic = supervisor.current
        if not is_candidate:
            agent.interviewer_said(text)
            # What the candidate is actually being asked, on their screen, in
            # the interviewer's own words rather than the prepared phrasing.
            task = asyncio.create_task(channel.spoken(text))
            presence_tasks.add(task)
            task.add_done_callback(presence_tasks.discard)
        record.add_turn(
            Speaker.CANDIDATE if is_candidate else Speaker.INTERVIEWER,
            TurnKind.ANSWER if is_candidate else TurnKind.QUESTION,
            text,
            start_ms=clock.now_ms(),
            end_ms=clock.now_ms(),
            section_id=topic.section_id if topic else None,
            question_id=topic.question_id if topic else None,
        )
        if on_turn is not None:
            _track(on_turn(record))

    @session.on("metrics_collected")
    def _on_metrics(event: Any) -> None:
        # Where a pipeline turn's time goes: waiting for the end of the
        # answer, transcribing it, Claude's first token, the first audio.
        if not speech.is_pipeline():
            return
        m = event.metrics
        kind = type(m).__name__
        if kind == "EOUMetrics":
            logger.info(
                "turn_timing",
                stage="end_of_turn",
                seconds=round(m.end_of_utterance_delay, 2),
                transcription=round(m.transcription_delay, 2),
            )
        elif kind == "LLMMetrics":
            logger.info(
                "turn_timing",
                stage="llm",
                first_token=round(m.ttft, 2),
                total=round(m.duration, 2),
                prompt=m.prompt_tokens,
                cached=m.prompt_cached_tokens,
            )
        elif kind == "TTSMetrics":
            logger.info("turn_timing", stage="tts", first_audio=round(m.ttfb, 2))
        elif kind == "STTMetrics":
            logger.info(
                "turn_timing",
                stage="stt",
                seconds=round(m.duration, 2),
                audio=round(m.audio_duration, 1),
            )

    @session.on("session_usage_updated")
    def _on_usage(event: SessionUsageUpdatedEvent) -> None:
        # The only place the live half of the bill exists. It fires about once a
        # second with running totals, so the last one wins and nothing is logged
        # here; the total is logged once when the interview ends.
        for model_usage in getattr(event.usage, "model_usage", ()):
            # Realtime token counts only: the pipeline voices are not priced
            # here yet, so their usage is left off rather than misread.
            if speech.is_pipeline():
                break
            record.live_usage = _usage_of(model_usage)

    # A candidate who closes the tab or clicks Leave used to leave the
    # interviewer talking to an empty room until the hard timeout, and if the
    # job was cancelled first, the transcript never reached Postgres. Ending on
    # departure, after a grace period for a dropped connection to come back,
    # sends the interview down the normal path: drain, persist, report.
    departure: dict[str, asyncio.TimerHandle] = {}

    def _end_after_departure() -> None:
        if finished.is_set():
            return
        logger.info("candidate_left", grace_seconds=CANDIDATE_LEFT_GRACE_SECONDS)
        if record.end_reason is None:
            record.end_reason = EndReason.CANDIDATE_LEFT
        finished.set()
        _track(
            record_issue(
                "candidate_left",
                f"The candidate left and did not return within "
                f"{CANDIDATE_LEFT_GRACE_SECONDS:.0f}s.",
                severity="warning",
                source="agent",
                interview_id=interview_id,
            )
        )

    @context.room.on("participant_disconnected")
    def _on_participant_left(participant: Any) -> None:
        if context.room.remote_participants or "timer" in departure:
            return
        departure["timer"] = asyncio.get_event_loop().call_later(
            CANDIDATE_LEFT_GRACE_SECONDS, _end_after_departure
        )

    @context.room.on("participant_connected")
    def _on_participant_back(participant: Any) -> None:
        timer = departure.pop("timer", None)
        if timer is not None:
            timer.cancel()

    @context.room.on("data_received")
    def _on_candidate_message(packet: Any) -> None:
        # The browser is the only thing that can see the candidate leave the
        # tab. Recorded as a fact with a timestamp and nothing else — the
        # interviewer is never told, because an interviewer that reacts to it
        # would be accusing someone of cheating on the evidence of a
        # notification, mid-sentence, out loud.
        message = parse_inbound(packet.data)
        if message not in _FOCUS_EVENTS:
            return
        record.events.append(
            InterviewEvent(
                type=_FOCUS_EVENTS[message],
                at_ms=clock.now_ms(),
                section_id=supervisor.current.section_id if supervisor.current else None,
                question_id=supervisor.current.question_id if supervisor.current else None,
                detail={},
            )
        )

    @session.on("user_state_changed")
    def _on_user_state(event: Any) -> None:
        new_state = str(getattr(event, "new_state", ""))
        silence.user_state(new_state, time.monotonic())
        # One per topic, on the first word only. What a recruiter wants to see is
        # how long someone sat with the question before answering it, and a
        # second onset mid-answer is a breath, not a second think.
        if str(getattr(event, "new_state", "")) == "speaking":
            # Voice activity counts as speaking too, so a transcript that comes
            # back empty can never lock the interview on one topic.
            agent.candidate_spoke()
        topic = supervisor.current
        if str(getattr(event, "new_state", "")) != "speaking" or topic is None:
            return
        if topic.question_id in answered:
            return
        answered.add(topic.question_id)
        record.events.append(
            InterviewEvent(
                type=EventType.ANSWER_STARTED,
                at_ms=clock.now_ms(),
                section_id=topic.section_id,
                question_id=topic.question_id,
                detail={},
            )
        )

    @session.on("agent_state_changed")
    def _on_agent_state(event: Any) -> None:
        state = str(getattr(event, "new_state", ""))
        silence.agent_state(state, time.monotonic())
        agent.interviewer_state(state)
        presence = {"speaking": "speaking", "listening": "listening", "thinking": "listening"}.get(
            state, "idle"
        )
        task = asyncio.create_task(channel.presence(presence))
        presence_tasks.add(task)
        task.add_done_callback(presence_tasks.discard)

    await session.start(
        room=context.room,
        agent=agent,
        room_input_options=RoomInputOptions(close_on_disconnect=False),
    )

    await context.wait_for_participant()
    logger.info("candidate_present")
    if consent_already_granted:
        # Not awaited: starting egress can take as long as LiveKit's request
        # timeout (23 s when egress is down), and the candidate sat in silence
        # for all of it before the greeting.
        async def _start_recording() -> None:
            if await on_recording_start():
                record.events.append(
                    InterviewEvent(
                        type=EventType.RECORDING_STARTED, at_ms=clock.now_ms(), detail={}
                    )
                )

        _track(_start_recording())

    # One instruction, once. This used to fire while the model was already
    # greeting, and the candidate heard "Hi Ratik, good to have you here"
    # restarted three times in thirty seconds.
    first_topic = await agent.issue_first_topic()
    session.generate_reply(
        instructions=opening_instructions(blueprint, candidate_name, first_topic=first_topic)
    )

    async def _break_silences() -> None:
        while not finished.is_set():
            await asyncio.sleep(1)
            nudge = silence.due(time.monotonic())
            if nudge is None:
                continue
            logger.info("silence_nudge", kind=nudge.value)
            # No tools: given next_topic, the model used a check-in to jump
            # topics just as the candidate began to answer.
            session.generate_reply(instructions=INSTRUCTIONS[nudge], tool_choice="none")

    watcher = asyncio.create_task(_break_silences())
    try:
        await asyncio.wait_for(finished.wait(), timeout=_hard_timeout(blueprint))
    except TimeoutError:
        logger.warning("conversation_hard_timeout")
        record.end_reason = EndReason.TIME_EXPIRED
        await record_issue(
            "conversation_hard_timeout",
            "The interview ran past its hard limit without finishing.",
            severity="warning",
            source="agent",
            interview_id=interview_id,
        )
    finally:
        watcher.cancel()
        # `aclose` force-interrupts whatever is playing. Since `finish_interview`
        # arrives in the same turn as the goodbye, closing straight away cut the
        # last sentence off in the candidate's ear — the final thing one of them
        # heard was "Thanks for walking me through all of that, Ratik. That's",
        # then nothing. Two milliseconds separated the tool call from the close.
        # Draining waits for the sentence to land.
        try:
            await asyncio.wait_for(session.drain(), timeout=GOODBYE_DRAIN_SECONDS)
        except TimeoutError, RuntimeError:
            logger.warning("goodbye_not_drained")
            await record_issue(
                "goodbye_not_drained",
                "The closing sentence did not finish playing before the call closed.",
                severity="warning",
                source="agent",
                interview_id=interview_id,
            )
        await channel.status("ended")
        # Bounded for the same reason as the drain: a reply stuck mid-generation
        # held the close open and the transcript never reached Postgres.
        try:
            await asyncio.wait_for(session.aclose(), timeout=SESSION_CLOSE_SECONDS)
        except TimeoutError:
            logger.warning("session_close_timed_out")
            await record_issue(
                "session_close_timed_out",
                "The voice session did not close cleanly; the transcript was saved anyway.",
                severity="warning",
                source="agent",
                interview_id=interview_id,
            )

    uncovered = supervisor.uncovered_questions()
    if uncovered:
        logger.info("questions_never_reached", count=len(uncovered))
    return record


def opening_instructions(
    blueprint: InterviewBlueprint, candidate_name: str, *, first_topic: str | None = None
) -> str:
    """What the interviewer says before the first real topic.

    The generated introduction is one personalised line; on its own it left
    candidates not knowing who was talking, how long this would take, or what
    was expected of them. This wraps it in a short, fixed briefing so every
    interview starts the same, clear way. The waiting room already explains the
    format in writing, so this stays brief: a long spoken preamble ran to fifty
    seconds before the candidate said a word.
    """
    first_name = (candidate_name or "").split()[0] if (candidate_name or "").strip() else ""
    text = (
        "Open the interview in English with a short, warm briefing, in your own "
        "words, as natural speech in four short sentences, under twenty-five seconds:\n"
        f"1. Greet {first_name or 'them'} by name and say you are an AI interviewer "
        f"running a first-round screen for the {blueprint.role_title} role, using the "
        "personal line under 'How you open' to show you have read their CV.\n"
        f"2. Explain the format: about {blueprint.total_minutes} minutes, a relaxed "
        "conversation about things they have actually done, topics shown on screen.\n"
        "3. Say it is fine to take a moment, to ask you to repeat, or to say they "
        "don't know, and that a person on the hiring team reviews it and decides.\n"
        "4. Ask if they are ready to begin.\n"
        "That is the ONLY question before the first topic. Wait for their reply. "
        "Do not repeat the greeting."
    )
    if first_topic:
        text += (
            "\nOnce they have replied, go straight into this first topic. It is "
            "already issued, so do not call next_topic for it, and do not ask "
            f"anything else first:\n{first_topic}"
        )
    else:
        text += " Once they have replied, call next_topic and ask the topic it gives you."
    return text


def _hard_timeout(blueprint: InterviewBlueprint) -> float:
    """A backstop, not a schedule.

    The interviewer ends the call itself. This only exists so a model that never
    calls ``finish_interview`` cannot hold a room, and a recording, open forever.
    """
    return blueprint.total_minutes * 60 * 2.5


__all__ = [
    "ENDPOINTING",
    "build_realtime_session",
    "build_session",
    "conduct",
    "opening_instructions",
]
