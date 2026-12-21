"""The interviewer's voice stack, chosen from the keys that are configured.

Two shapes of session conduct the same interview, with the same instructions,
tools and turn-taking rules:

- "openai": one speech-to-speech model (gpt-realtime) hears and speaks. The
  most natural and the quickest to reply. Used whenever an OpenAI key is set.
- a pipeline, when there is no OpenAI key: speech-to-text, then Claude as the
  interviewer, then text-to-speech. Speech goes through ElevenLabs when its
  key is set ("elevenlabs"), and otherwise through Whisper and Kokoro running
  on this machine ("local"), which is free and needs no key at all.

`settings.voice_provider` overrides the choice.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import AgentSession, stt, tts
from livekit.plugins import anthropic, elevenlabs

from screening.core.config import settings
from screening.core.logging import get_logger

logger = get_logger(__name__)

PIPELINE_PROVIDERS = ("elevenlabs", "local")


def is_pipeline() -> bool:
    return settings.resolved_voice_provider in PIPELINE_PROVIDERS


def speech_in_and_out() -> tuple[stt.STT[Any], tts.TTS[Any]]:
    """Speech-to-text and text-to-speech for a pipeline session."""
    if settings.resolved_voice_provider == "elevenlabs":
        key = settings.elevenlabs_api_key.get_secret_value()
        voice: dict[str, Any] = (
            {"voice_id": settings.elevenlabs_voice_id} if settings.elevenlabs_voice_id else {}
        )
        return (
            # Streaming recognition, so the transcript is ready as they stop.
            elevenlabs.STT(api_key=key, use_realtime=True, tag_audio_events=False),
            elevenlabs.TTS(api_key=key, model=settings.elevenlabs_tts_model, **voice),
        )
    from screening.realtime.local_voice import LocalSTT, LocalTTS

    return LocalSTT(model=settings.local_stt_model), LocalTTS(voice=settings.local_tts_voice)


def prewarm(userdata: dict[str, Any]) -> None:
    """Load local speech models when the worker starts, not when a candidate speaks.

    On first run this also downloads them, which would otherwise happen in the
    middle of someone's first answer.
    """
    if settings.resolved_voice_provider != "local":
        return
    speech_to_text, text_to_speech = speech_in_and_out()
    speech_to_text.prewarm()
    text_to_speech.prewarm()
    userdata["speech"] = (speech_to_text, text_to_speech)
    logger.info("local_voice_ready", stt=settings.local_stt_model, tts=settings.local_tts_voice)


def build_pipeline_session(userdata: dict[str, Any], **turn_options: Any) -> AgentSession[Any]:
    """Speech-to-text, Claude, text-to-speech, under the same turn-taking rules."""
    speech_to_text, text_to_speech = userdata.get("speech") or speech_in_and_out()
    logger.info(
        "voice_session",
        provider=settings.resolved_voice_provider,
        llm=settings.pipeline_llm_model,
    )
    return AgentSession(
        stt=speech_to_text,
        llm=anthropic.LLM(
            model=settings.pipeline_llm_model,
            api_key=settings.anthropic_api_key.get_secret_value(),
            # Spoken turns are short; a cap keeps a runaway reply from
            # monologuing over the candidate.
            max_tokens=600,
            # The brief, the tools and the conversation so far are resent on
            # every turn; caching them cuts the time to the first word.
            caching="ephemeral",
        ),
        tts=text_to_speech,
        vad=userdata["vad"],
        **turn_options,
    )
