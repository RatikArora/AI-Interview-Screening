"""Which voice conducts the interview depends only on the keys present."""

from __future__ import annotations

import pytest

from screening.core.config import Settings


def _settings(**overrides: str) -> Settings:
    base = {"anthropic_api_key": "a", "openai_api_key": "", "elevenlabs_api_key": ""}
    return Settings(_env_file=None, **{**base, "voice_provider": "auto", **overrides})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({"openai_api_key": "o", "elevenlabs_api_key": "e"}, "openai"),
        ({"openai_api_key": "o"}, "openai"),
        ({"elevenlabs_api_key": "e"}, "elevenlabs"),
        ({}, "local"),
        ({"openai_api_key": "o", "voice_provider": "local"}, "local"),
    ],
)
def test_voice_follows_the_keys(keys: dict[str, str], expected: str) -> None:
    assert _settings(**keys).resolved_voice_provider == expected


def test_without_openai_no_tier_uses_it() -> None:
    settings = _settings()
    tiers = ("model_nano", "model_fast", "model_writer", "model_analyst", "model_reasoning")
    assert all(getattr(settings, tier).startswith("claude") for tier in tiers)


def test_with_openai_the_tiers_are_untouched() -> None:
    assert _settings(openai_api_key="o").model_analyst.startswith("gpt")
