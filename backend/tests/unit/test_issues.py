"""The issues tracker's pure parts and its never-raise guarantee."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from screening.services import issues


def test_known_kinds_get_plain_titles() -> None:
    assert issues.title_for("recording_start_failed") == "Recording failed to start"


def test_unknown_kinds_still_get_a_readable_title() -> None:
    assert issues.title_for("something_new_broke") == "Something new broke"


def test_messages_are_collapsed_and_capped() -> None:
    assert issues.clip("a\n  b\tc") == "a b c"
    long = issues.clip("x" * 2000)
    assert len(long) == issues.MAX_MESSAGE_CHARS and long.endswith("…")


def test_browsers_cannot_invent_kinds() -> None:
    assert "browser_error" in issues.BROWSER_KINDS
    assert "recording_start_failed" not in issues.BROWSER_KINDS


def test_recording_an_issue_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenScope:
        async def __aenter__(self) -> Any:
            raise RuntimeError("database is down")

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(issues, "ENABLED", True)
    monkeypatch.setattr(issues, "session_scope", BrokenScope)
    asyncio.run(issues.record_issue("agent_error", "boom"))


def test_provider_errors_are_classified_by_cause() -> None:
    classify = issues.classify_provider_error
    assert classify("Error code: 401 - invalid_api_key") == "provider_key_invalid"
    assert classify("429 insufficient_quota: credit balance exhausted") == "provider_out_of_credit"
    assert classify("Connection reset by peer") == "llm_provider_error"
