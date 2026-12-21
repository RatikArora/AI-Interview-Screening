"""Free, offline speech for the interview: Whisper to listen, Kokoro to speak.

Both run on this machine (Whisper through MLX on Apple silicon, Kokoro through
ONNX), so an interview needs no speech provider and no key. They are the last
fallback, used when neither OpenAI nor ElevenLabs is configured: the voice is
less natural than either, and each reply waits for a whole transcription.

The weights download on first use and are cached: Whisper large-v3-turbo
(about 1.6 GB, from Hugging Face) and Kokoro v1.0 (about 325 MB plus 28 MB
of voices, from the kokoro-onnx releases).

Install with `uv sync --extra local-voice`.
"""

from __future__ import annotations

import asyncio
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from livekit import rtc
from livekit.agents import (
    DEFAULT_API_CONNECT_OPTIONS,
    APIConnectOptions,
    stt,
    tts,
)
from livekit.agents.types import NOT_GIVEN, NotGivenOr
from livekit.agents.utils import AudioBuffer

from screening.core.logging import get_logger

logger = get_logger(__name__)

WHISPER_SAMPLE_RATE = 16_000
KOKORO_SAMPLE_RATE = 24_000
CACHE = Path.home() / ".cache" / "ai-screening" / "kokoro"
KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
# Full precision: the int8 build is smaller but up to three times slower on ARM.
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")
# Whisper writes these for silence or noise, never for anything said.
HALLUCINATIONS = {"", "you", "thank you.", "thanks for watching!", "."}


class LocalSTT(stt.STT[Any]):
    """Whisper on Apple silicon, one finished utterance at a time.

    Not streaming: the session's voice activity detector cuts the audio into
    utterances, and each is transcribed whole. English and Hindi are both
    recognised, so Hinglish answers are kept as said.
    """

    def __init__(self, *, model: str) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._model = model
        # MLX runs one transcription at a time; queued ones wait their turn.
        self._lock = asyncio.Lock()

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider(self) -> str:
        return "local-whisper"

    def prewarm(self) -> None:
        """Load (and on first run download) the model before anyone speaks."""
        silence = np.zeros(WHISPER_SAMPLE_RATE // 2, dtype=np.float32)
        self._transcribe(silence)

    def _transcribe(self, audio: np.ndarray[Any, Any]) -> tuple[str, str]:
        import mlx_whisper  # optional extra: imported only when this voice is used

        result = mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=self._model,
            condition_on_previous_text=False,
            # Interviews in India code-switch; naming the topic steers the
            # vocabulary without pinning the language.
            initial_prompt="A job interview with a software engineer.",
        )
        return str(result.get("text", "")).strip(), str(result.get("language", "en"))

    async def _recognize_impl(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions,
    ) -> stt.SpeechEvent:
        frame = rtc.combine_audio_frames(buffer)
        audio = _to_whisper_input(frame)
        async with self._lock:
            text, detected = await asyncio.to_thread(self._transcribe, audio)
        if text.lower() in HALLUCINATIONS:
            text = ""
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(text=text, language=detected)],  # type: ignore[arg-type]
        )


def _to_whisper_input(frame: rtc.AudioFrame) -> np.ndarray[Any, Any]:
    """Mono float32 at 16 kHz, which is what Whisper was trained on."""
    samples = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
    if frame.num_channels > 1:
        samples = samples.reshape(-1, frame.num_channels).mean(axis=1)
    if frame.sample_rate != WHISPER_SAMPLE_RATE:
        duration = len(samples) / frame.sample_rate
        target = np.linspace(0, len(samples) - 1, int(duration * WHISPER_SAMPLE_RATE))
        samples = np.interp(target, np.arange(len(samples)), samples).astype(np.float32)
    return samples


class LocalTTS(tts.TTS[Any]):
    """Kokoro, an 82M-parameter open voice, synthesised on this machine.

    Not streaming: the session splits the interviewer's reply into sentences
    and each is synthesised whole, so the first sentence plays while the rest
    is still being written.
    """

    def __init__(self, *, voice: str) -> None:
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False),
            sample_rate=KOKORO_SAMPLE_RATE,
            num_channels=1,
        )
        self._voice = voice
        self._engine: Any = None
        self._lock = asyncio.Lock()

    @property
    def model(self) -> str:
        return "kokoro-v1.0"

    @property
    def provider(self) -> str:
        return "local-kokoro"

    def engine(self) -> Any:
        if self._engine is None:
            from kokoro_onnx import Kokoro  # optional extra

            model, voices = (_cached(name) for name in KOKORO_FILES)
            self._engine = Kokoro(str(model), str(voices))
        return self._engine

    def prewarm(self) -> None:
        self.engine()

    def synthesize(
        self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> tts.ChunkedStream:
        return _KokoroStream(tts=self, input_text=text, conn_options=conn_options)


class _KokoroStream(tts.ChunkedStream):
    def __init__(self, *, tts: LocalTTS, input_text: str, conn_options: APIConnectOptions) -> None:
        super().__init__(tts=tts, input_text=input_text, conn_options=conn_options)
        self._local: LocalTTS = tts

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        output_emitter.initialize(
            request_id=uuid.uuid4().hex,
            sample_rate=KOKORO_SAMPLE_RATE,
            num_channels=1,
            mime_type="audio/pcm",
        )
        engine = self._local.engine()
        async with self._local._lock:
            samples, _ = await asyncio.to_thread(
                engine.create, self.input_text, voice=self._local._voice, speed=1.0, lang="en-us"
            )
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        output_emitter.push(pcm.tobytes())
        output_emitter.flush()


def _cached(name: str) -> Path:
    path = CACHE / name
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        logger.info("kokoro_download", file=name)
        partial = path.with_suffix(path.suffix + ".part")
        urllib.request.urlretrieve(KOKORO_RELEASE + name, partial)  # noqa: S310 (fixed https URL)
        partial.rename(path)
    return path
