"""The LiveKit agent worker.

Registered under an explicit agent name, so it is never dispatched
automatically: a room only gets an interviewer when the API creates a dispatch
carrying that interview's id. Automatic dispatch would attach an interviewer to
any room that happened to exist, which for a recorded hiring interview is not an
acceptable failure mode.

Run with ``python -m screening.realtime.worker`` — on the host locally, since
WebRTC media does not survive Docker Desktop's NAT. See docker-compose.yml.
"""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    JobProcess,
    RoomInputOptions,
)
from livekit.plugins import openai, silero

from screening.core.config import settings
from screening.core.errors import RealtimeError
from screening.core.logging import bind_context, configure_logging, get_logger
from screening.domain.state_machine import InterviewMachine, RepeatRequested
from screening.realtime import speech
from screening.realtime.channel import CandidateChannel, Inbound, parse_inbound
from screening.realtime.session import InterviewConductor

logger = get_logger(__name__)


def prewarm(process: JobProcess) -> None:
    """Load the voice activity detector once per process, not once per call.

    Silero takes a noticeable moment to initialise; paying that on the first
    candidate's connection would show up as dead air at the worst moment.
    """
    # 0.8 s of silence before speech counts as ended (default 0.55): a slow or
    # thoughtful speaker pauses between phrases, and the interviewer must not
    # treat that breath as the end of their answer.
    process.userdata["vad"] = silero.VAD.load(min_silence_duration=0.8)
    # Local speech models load here too; download them first with
    # `make voice-models`, or the first start spends minutes downloading.
    speech.prewarm(process.userdata)


# Credentials are passed explicitly rather than left to the SDK's own
# LIVEKIT_* environment lookup. Settings are read from .env by pydantic and
# never exported to the process environment, so the ambient path only ever
# worked inside Docker, where compose happened to inject the same variables.
#
# setup_fnc is passed by reference, never as a lambda: it is pickled into each
# job process, and a lambda is unpicklable — which surfaces at dispatch time as
# "no process became available", not at import.
server = AgentServer(
    ws_url=settings.livekit_url,
    api_key=settings.livekit_api_key.get_secret_value(),
    api_secret=settings.livekit_api_secret.get_secret_value(),
    setup_fnc=prewarm,
    # Keep one job process loaded and waiting, so a candidate never waits on a
    # cold spawn. In dev mode the SDK keeps none, and the first spawn after a
    # restart (imports plus the VAD model) ran past the 10 s default on a busy
    # laptop: three failed spawns, and the candidate sat alone in the room.
    num_idle_processes=1,
    initialize_process_timeout=60.0,
    # LiveKit's own limit makes a worker above 70% CPU refuse calls so that
    # another can take them. On one machine there is no other: a busy laptop
    # refused the only interview, and the candidate sat alone in the room.
    load_threshold=math.inf if settings.is_local else 0.7,
)


def _interview_id_from(context: JobContext) -> str:
    """Read the interview id out of the dispatch metadata.

    Refusing to start without one is deliberate. A worker that invented a
    fallback would happily conduct an interview it cannot attribute, and the
    recording would have nowhere to go.
    """
    raw = (context.job.metadata or "").strip()
    if not raw:
        raise RealtimeError("dispatch metadata is missing; cannot identify the interview")
    try:
        payload: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RealtimeError(f"dispatch metadata is not valid JSON: {exc}") from exc

    interview_id = payload.get("interview_id")
    if not isinstance(interview_id, str) or not interview_id:
        raise RealtimeError("dispatch metadata has no interview_id")
    return interview_id


@server.rtc_session(agent_name=settings.livekit_agent_name)
async def conduct_interview(context: JobContext) -> None:
    """LiveKit's entrypoint for one interview.

    Wrapped so a crash leaves something behind. An exception here otherwise
    reaches only the worker's stderr, and the interview it ruined is left at
    IN_PROGRESS for the reconciler to mark abandoned ten minutes later with no
    account of what happened. The exception is always re-raised: LiveKit still
    needs to see the job fail, and the reconciler is still the thing that moves
    the interview out of IN_PROGRESS.
    """
    configure_logging()
    interview_id = "unknown"
    try:
        interview_id = _interview_id_from(context)
        await _conduct(context, interview_id)
    except Exception as exc:
        logger.exception("interview_job_failed", interview_id=interview_id)
        if interview_id != "unknown":
            from screening.services.interviews.loader import record_agent_error

            await record_agent_error(interview_id, exc, phase="conduct")
        raise


async def _conduct(context: JobContext, interview_id: str) -> None:
    bind_context(interview_id=interview_id, room=context.room.name)
    logger.info("interview_job_accepted")

    from screening.services.interviews.loader import load_blueprint

    conductable = await load_blueprint(interview_id)
    blueprint = conductable.blueprint

    await context.connect()

    if settings.interviewer_mode == "conversation":
        await _conduct_conversationally(context, interview_id, conductable)
        return

    # No `llm=`. The state machine writes every word the interviewer says, and
    # LiveKit skips reply generation when no LLM is configured — so the model
    # cannot invent a question. See realtime/session.py.
    session = _build_session(context)

    from screening.services.interviews import session_state
    from screening.services.interviews.recording import start_recording, stop_recording

    recording: dict[str, str] = {}
    resumed = await session_state.load(interview_id)

    async def begin_recording(offset_seconds: int = 0) -> None:
        started = await start_recording(
            interview_id, context.room.name, offset_seconds=offset_seconds
        )
        if started is not None:
            recording["egress_id"], recording["key"] = started

    # Consent normally arrives from the pre-flight screen. The spoken flow is
    # kept as the fallback, so recording can never begin without a grant.
    machine = InterviewMachine(blueprint, require_consent=not conductable.consent_already_granted)
    conductor = InterviewConductor(
        machine=machine,
        session=session,
        interview_id=interview_id,
        channel=CandidateChannel(context.room),
        # Checkpointed after every observation so a dropped call resumes rather
        # than restarting; see services/interviews/session_state.py.
        persist=lambda state, record: session_state.save(interview_id, state, record),
        resume_from=resumed,
        on_recording_start=begin_recording,
    )
    conductor.attach()

    @context.room.on("data_received")
    def _on_candidate_message(packet: rtc.DataPacket) -> None:
        # The only thing the browser may ask for. Anything else is discarded
        # rather than interpreted; see realtime/channel.py.
        if parse_inbound(packet.data) is Inbound.REPEAT:
            logger.info("repeat_requested")
            conductor.observe(RepeatRequested(at_ms=conductor.elapsed_ms))

    await session.start(
        room=context.room,
        agent=Agent(instructions=blueprint.interviewer_persona),
        room_input_options=RoomInputOptions(close_on_disconnect=False),
    )

    # Explicit dispatch puts the interviewer in the room before the candidate
    # opens the page. Without this wait it asks for recording consent to an
    # empty room, gets no reply three times over, and ends the interview as
    # declined before anyone has heard a word.
    await context.wait_for_participant()
    logger.info("candidate_present")

    # A rejoin never re-fires the consent event, so the resumed half of an
    # interview would otherwise go unrecorded. Consent is already on record by
    # definition — the interview was in progress — so restart into a new segment.
    if resumed is not None and resumed[0].consent_granted:
        await begin_recording(offset_seconds=resumed[0].elapsed_ms // 1000)

    try:
        record = await conductor.run()
    finally:
        if "egress_id" in recording:
            await stop_recording(interview_id, recording["egress_id"])
        await session.aclose()

    logger.info(
        "interview_transcript_captured",
        turns=len(record.turns),
        events=len(record.events),
        end_reason=record.end_reason.value if record.end_reason else None,
    )

    from screening.services.interviews.loader import persist_interview_record

    await persist_interview_record(interview_id, record, audio_key=recording.get("key"))
    # Only once the transcript is safely in Postgres. Clearing earlier would
    # turn a failed write into a lost interview.
    await session_state.clear(interview_id)


async def _conduct_conversationally(
    context: JobContext, interview_id: str, conductable: Any
) -> None:
    """Run the interview as a conversation rather than a reading.

    Kept beside the scripted path rather than replacing it outright, so the two
    can be pointed at the same blueprint and compared on a real candidate before
    the old one is deleted.
    """
    from screening.realtime.conversation import conduct
    from screening.services.interviews.loader import persist_interview_record
    from screening.services.interviews.recording import start_recording, stop_recording

    recording: dict[str, str] = {}

    async def begin_recording() -> bool:
        started = await start_recording(interview_id, context.room.name)
        if started is None:
            return False
        recording["egress_id"], recording["key"] = started
        return True

    from screening.domain.state_machine import EndReason
    from screening.realtime.session import InterviewRecord
    from screening.services.interviews import session_state

    record = InterviewRecord(consent_granted=conductable.consent_already_granted)
    try:
        await conduct(
            context,
            interview_id=interview_id,
            blueprint=conductable.blueprint,
            role=conductable.role_spec,
            job_description=conductable.job_description,
            candidate_name=conductable.candidate_name,
            recruiter_notes=conductable.recruiter_notes,
            on_recording_start=begin_recording,
            consent_already_granted=conductable.consent_already_granted,
            record=record,
            on_turn=lambda current: session_state.save_transcript(interview_id, current),
        )
    finally:
        # Runs on cancellation too (room closed, worker restarted). Shielded so
        # the save itself is not cancelled; without it, everything said so far
        # was lost and the interview sat at IN_PROGRESS forever.
        if record.end_reason is None:
            record.end_reason = EndReason.TECHNICAL_FAILURE
        logger.info(
            "interview_transcript_captured",
            turns=len(record.turns),
            end_reason=record.end_reason.value,
            live_usage=record.live_usage,
        )
        await asyncio.shield(
            _finish(interview_id, record, recording, stop_recording, persist_interview_record)
        )


async def _finish(
    interview_id: str,
    record: Any,
    recording: dict[str, str],
    stop_recording: Any,
    persist_interview_record: Any,
) -> None:
    from screening.services.interviews import session_state

    if "egress_id" in recording:
        await stop_recording(interview_id, recording["egress_id"])
    await persist_interview_record(interview_id, record, audio_key=recording.get("key"))
    await session_state.clear(interview_id)


def _build_session(context: JobContext) -> AgentSession[Any]:
    if speech.is_pipeline():
        speech_to_text, text_to_speech = (
            context.proc.userdata.get("speech") or speech.speech_in_and_out()
        )
    else:
        api_key = settings.openai_api_key.get_secret_value()
        speech_to_text = openai.STT(model=settings.stt_model, api_key=api_key)
        text_to_speech = openai.TTS(
            model=settings.tts_model, voice=settings.tts_voice, api_key=api_key
        )
    return AgentSession(
        stt=speech_to_text,
        tts=text_to_speech,
        vad=context.proc.userdata["vad"],
        # Candidates pause mid-thought when recalling a real project. Cutting in
        # after a normal conversational beat makes the interviewer feel rude and
        # produces truncated answers, which then read as weak evidence.
        min_endpointing_delay=0.9,
        max_endpointing_delay=8.0,
    )


def main() -> None:
    """Run the worker directly.

    Deliberately not LiveKit's click CLI: that path is deprecated in 1.6, and
    Docker is already our process manager, so a subcommand adds nothing. Dev
    mode follows APP_ENV rather than an argument nobody would remember to pass.
    """
    configure_logging()
    if not settings.livekit_url:
        raise RealtimeError("LIVEKIT_URL is not configured")
    logger.info("interviewer_worker_starting", agent_name=settings.livekit_agent_name)
    asyncio.run(server.run(devmode=settings.is_local))


if __name__ == "__main__":
    main()
