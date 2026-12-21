"""Typed application settings.

Configuration is read once at import time and validated. Anything missing or
malformed fails at startup rather than at the moment it is first used, so a
misconfigured deployment never reaches a candidate mid-interview.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[4]

Environment = Literal["local", "staging", "production"]

# The outer bounds, fixed in two places that configuration cannot reach: the
# ``scheduled_minutes`` CHECK constraint and InterviewBlueprint.total_minutes.
# Kept here as constants so the policy below can be validated against them.
CONTRACT_MIN_MINUTES = 10
CONTRACT_MAX_MINUTES = 45

# The Claude model each OpenAI-backed tier falls back to when no OpenAI key is
# set: the same shape of task, from the other provider.
CLAUDE_FALLBACKS = {
    "model_nano": "claude-haiku-4-5",
    "model_fast": "claude-haiku-4-5",
    "model_analyst": "claude-sonnet-5",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # --- runtime ---
    app_env: Environment = "local"
    debug: bool = True
    api_base_url: str = "http://localhost:8000"
    # Vite's default port — where the candidate app actually serves in dev.
    candidate_app_url: str = "http://localhost:5173"
    # The two frontends are separate origins: one is staff-only behind SSO, the
    # other is opened by external candidates from an emailed link.
    recruiter_app_url: str = "http://localhost:3001"

    # Signs candidate interview links. Must be overridden outside local.
    secret_key: SecretStr = SecretStr("dev-only-insecure-change-me")

    # --- datastores ---
    database_url: str = "postgresql+asyncpg://screening:screening@localhost:5434/screening"
    redis_url: str = "redis://localhost:6380/0"

    # --- AI providers ---
    anthropic_api_key: SecretStr
    # Optional. Without it every OpenAI model falls back to Claude: text tiers
    # to their Claude equivalents, and the live interview to a speech pipeline
    # (see `voice_provider`).
    openai_api_key: SecretStr = SecretStr("")
    # Optional. Speech in and out for the pipeline voice when OpenAI is absent.
    elevenlabs_api_key: SecretStr = SecretStr("")

    # Optional. Only public repositories are read, so this buys rate limit
    # (5,000 requests an hour rather than 60), not access.
    github_token: SecretStr = SecretStr("")

    # Model tiers. Work is split across narrow agents, and each tier is chosen
    # by the shape of its task rather than by how important the task feels.
    # See llm/models.py for the full rationale.
    model_nano: str = "gpt-5.4-nano"
    model_fast: str = "gpt-5.4-mini"
    # Claude writes markedly more natural interviewer speech than equivalently
    # priced alternatives, which is the entire job of this tier.
    model_writer: str = "claude-sonnet-5"
    model_analyst: str = "gpt-5.5"
    # Reserved for small-output, high-leverage decisions only: what the
    # interview should be about, and the final evidence-bound report. Both emit
    # under ~2k tokens, so the strongest model costs pennies here.
    model_reasoning: str = "claude-opus-5"

    # --- live interview voice ---
    # Which voice stack conducts the interview. "auto" picks, in order:
    # "openai" (one speech-to-speech model) when an OpenAI key is set; else a
    # pipeline with Claude as the interviewer and speech through "elevenlabs"
    # when its key is set; else "local" (Whisper and Kokoro on this machine,
    # free and offline, `uv sync --extra local-voice`).
    voice_provider: Literal["auto", "openai", "elevenlabs", "local"] = "auto"
    # The interviewer's model on the pipeline voices.
    pipeline_llm_model: str = "claude-sonnet-5"
    elevenlabs_voice_id: str = ""
    elevenlabs_tts_model: str = "eleven_flash_v2_5"
    local_stt_model: str = "mlx-community/whisper-large-v3-turbo"
    local_tts_voice: str = "af_heart"
    # "conversation" runs a speech-to-speech model that holds a real
    # conversation within the prepared topics; "scripted" reads the blueprint
    # out verbatim and cannot deviate. Scripted is kept so the two can be run
    # against the same blueprint and compared.
    interviewer_mode: str = "conversation"
    realtime_model: str = "gpt-realtime"
    stt_model: str = "gpt-4o-transcribe"
    tts_model: str = "gpt-4o-mini-tts"
    tts_voice: str = "cedar"
    # How long a silence runs before the interviewer offers encouragement. It
    # no longer advances anything — the question is held for its full minimum
    # either way — so this is purely "how long before saying take your time".
    # Twelve seconds was the old value and it was far too eager: someone
    # gathering their thoughts on a technical question was interrupted before
    # they had begun.
    silence_timeout_seconds: float = 25.0
    # A transcript this short is a filler noise ("mm", "yeah"), not a turn.
    min_transcript_words: int = 2
    # How long the candidate must be silent after speaking before the answer is
    # treated as finished. Speech-to-text emits a "final" transcript at every
    # pause, and a pause is not the end of an answer — someone drawing breath
    # mid-explanation used to be interrupted or moved past. Long enough to think
    # inside a sentence, short enough not to feel abandoned once they stop.
    answer_settle_seconds: float = 4.5

    # --- LiveKit ---
    livekit_url: str = ""
    livekit_api_key: SecretStr = SecretStr("")
    livekit_api_secret: SecretStr = SecretStr("")
    # Explicit dispatch targets this exact string; see realtime/worker.py.
    livekit_agent_name: str = "screening-interviewer"

    # --- recording quality ---
    # LiveKit's lowest preset is 720p30, which is more than a talking head needs
    # and more than the free storage tier can hold. 480p15 is roughly a fifth of
    # the bytes. Nothing in the report is derived from the video, so this trades
    # away nothing the product depends on — raise it when storage allows.
    #
    # Rough sizes for a 15-minute interview at these defaults: about 45 MB with
    # video, about 11 MB audio-only.
    recording_width: int = 854
    recording_height: int = 480
    # Fifteen rather than thirty. Halves the video bitrate for footage of
    # somebody sitting still and talking.
    recording_framerate: int = 15
    recording_video_bitrate_kbps: int = 400
    # Not economised on: the audio *is* the interview, and it is what somebody
    # listens to when a quoted finding looks wrong. Transparent for speech.
    recording_audio_bitrate_kbps: int = 96
    # The cheapest option by a wide margin, and it costs only the ability to see
    # the candidate. Off by default because a recruiter contesting how an
    # interview was conducted usually wants the picture too.
    recording_audio_only: bool = False

    # --- object storage (Supabase Storage in production, MinIO locally) ---
    storage_endpoint_url: str = "http://localhost:9000"
    storage_access_key: SecretStr = SecretStr("screening")
    storage_secret_key: SecretStr = SecretStr("screening123")
    storage_bucket: str = "screening"
    storage_region: str = "auto"

    # --- recruiter auth ---
    # Create a free OAuth 2.0 Web client in Google Cloud console under the
    # Google Workspace, add `google_redirect_uri` to its authorised redirect
    # URIs, and paste both values here. Until they are set, sign-in falls back
    # to the local-only path below — which refuses outright off localhost.
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_redirect_uri: str = "http://localhost:8000/api/v1/auth/google/callback"
    # Where the browser lands after a successful sign-in.
    console_url: str = "http://localhost:5173"
    # Only Workspace accounts on this domain may sign in.
    allowed_email_domain: str = "example.com"
    # Local only: let ANY verified Google account sign in, personal Gmail
    # included, ignoring the domain above. A recruiter session reads every
    # candidate's data, so this is refused at startup outside APP_ENV=local.
    allow_any_google_account: bool = False
    session_ttl_hours: int = 12

    # Transcribes the candidate's side of a live interview. Not the same choice
    # as `stt_model`: this one has to accept `languages`, which `gpt-4o-*` does
    # not — the API rejects the session outright rather than ignoring it.
    realtime_transcribe_model: str = "gpt-live-transcribe"
    # What the candidate may speak. Naming both keeps room noise from being
    # transcribed as Portuguese or Japanese — which once made an interview open
    # in Portuguese — while letting people code-switch, which in India is simply
    # how colleagues talk. Widen it per deployment; do not narrow it to one.
    interview_languages: list[str] = ["en", "hi"]

    # Public jobs listing to import roles from. Each linked /jobs/<id> page must
    # publish a schema.org JobPosting block (see services/roles.py).
    jobs_board_url: str = "https://otavo.ai/jobs"

    # --- interview policy ---
    default_interview_minutes: int = 15
    min_interview_minutes: int = 10
    # 40, not 30: the console's length dropdown already offered 40, so choosing
    # it 422'd against a 30 cap. The contract and the DB check both allow up to
    # CONTRACT_MAX_MINUTES (45), so this only widens the request validator to
    # what the rest of the system already accepts — and a longer slot is the
    # whole point of a deeper interview.
    max_interview_minutes: int = 40
    # How long a candidate invite stays usable.
    invite_ttl_hours: int = 168
    # How long a candidate's personal data is kept after their interview is
    # created. Under DPDP and GDPR this has to be a finite, stated period, and
    # a scheduled job enforces it; see workers/tasks.purge_expired_candidates.
    candidate_retention_days: int = 365
    # Grace window for rejoining after a dropped connection.
    reconnect_grace_seconds: int = 300

    # --- cost ceilings, enforced by the LLM gateway ---
    max_prep_cost_usd: float = 1.50
    max_analysis_cost_usd: float = 2.00
    # The deep re-analysis runs every reader on the reasoning model and adds an
    # adversarial verification per competency, so it costs several times the
    # standard pass. It is opt-in, one interview at a time, so the higher ceiling
    # is bounded by how often a recruiter clicks the button.
    max_deep_analysis_cost_usd: float = 8.00
    max_realtime_minutes: int = 35

    # --- observability ---
    sentry_dsn: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_host: str = "https://cloud.langfuse.com"
    log_level: str = "INFO"
    log_json: bool = False

    @field_validator("model_nano", "model_fast", "model_writer", "model_analyst", "model_reasoning")
    @classmethod
    def _reject_disallowed_models(cls, value: str) -> str:
        if "fable" in value.lower():
            raise ValueError(f"model '{value}' is not approved for this platform")
        return value

    @field_validator("secret_key")
    @classmethod
    def _reject_default_secret_outside_local(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value().startswith("dev-only"):
            # Deliberately not raising here: local development must work out of
            # the box. The production guard lives in validate_for_production().
            return value
        if len(value.get_secret_value()) < 32:
            raise ValueError("secret_key must be at least 32 characters")
        return value

    @model_validator(mode="after")
    def _interview_length_is_within_the_contract(self) -> Settings:
        """Policy must sit inside the bounds the blueprint and the database allow.

        Three ranges exist: the database CHECK, the blueprint contract, and this
        policy. The first two are the outer limit, 10 to 45; this one is the
        narrower operating range. Configuring a policy outside the contract
        would produce blueprints that fail validation only at compile time,
        after a preparation run has already been paid for.
        """
        if not CONTRACT_MIN_MINUTES <= self.min_interview_minutes <= self.max_interview_minutes:
            raise ValueError(
                f"min_interview_minutes must be between {CONTRACT_MIN_MINUTES} and "
                "max_interview_minutes"
            )
        if self.max_interview_minutes > CONTRACT_MAX_MINUTES:
            raise ValueError(f"max_interview_minutes cannot exceed {CONTRACT_MAX_MINUTES}")
        if (
            not self.min_interview_minutes
            <= self.default_interview_minutes
            <= (self.max_interview_minutes)
        ):
            raise ValueError("default_interview_minutes must fall inside the configured range")
        return self

    @property
    def openai_enabled(self) -> bool:
        return bool(self.openai_api_key.get_secret_value().strip())

    @property
    def resolved_voice_provider(self) -> str:
        """The voice stack this process will use: see `voice_provider`."""
        if self.voice_provider != "auto":
            return self.voice_provider
        if self.openai_enabled:
            return "openai"
        if self.elevenlabs_api_key.get_secret_value().strip():
            return "elevenlabs"
        return "local"

    @model_validator(mode="after")
    def _without_openai_use_claude(self) -> Settings:
        """With no OpenAI key, no tier may name an OpenAI model."""
        if not self.openai_enabled:
            for name, fallback in CLAUDE_FALLBACKS.items():
                if getattr(self, name).startswith("gpt"):
                    # Settings are frozen once built; this is still building them.
                    object.__setattr__(self, name, fallback)
        return self

    @property
    def is_local(self) -> bool:
        return self.app_env == "local"

    @property
    def any_google_account(self) -> bool:
        """Whether sign-in skips the Workspace domain check. Never off local."""
        return self.allow_any_google_account and self.is_local

    @property
    def sync_database_url(self) -> str:
        """Alembic and Celery run through psycopg3's synchronous driver."""
        return self.database_url.replace("+asyncpg", "+psycopg")

    def validate_for_production(self) -> None:
        """Fail loudly if a deployment is missing something that matters."""
        if self.is_local:
            return
        problems: list[str] = []
        if self.secret_key.get_secret_value().startswith("dev-only"):
            problems.append("secret_key is still the development default")
        if self.debug:
            problems.append("debug must be disabled")
        if self.allow_any_google_account:
            problems.append("allow_any_google_account is for local development only")
        for name in ("livekit_url",):
            if not getattr(self, name):
                problems.append(f"{name} is not set")
        if not self.livekit_api_secret.get_secret_value():
            problems.append("livekit_api_secret is not set")
        if problems:
            raise RuntimeError("invalid production configuration: " + "; ".join(problems))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings: Settings = get_settings()


__all__ = ["REPO_ROOT", "Environment", "Settings", "get_settings", "settings"]
