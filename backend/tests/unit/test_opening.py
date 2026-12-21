"""The interviewer's opening briefing."""

from __future__ import annotations

from types import SimpleNamespace

from screening.realtime.conversation import opening_instructions


def _bp(minutes: int = 15) -> SimpleNamespace:
    return SimpleNamespace(role_title="Forward Deployed Engineer", total_minutes=minutes)


def test_the_opening_says_who_what_and_how_long() -> None:
    text = opening_instructions(_bp(15), "Aarav Demo")  # type: ignore[arg-type]
    assert "Aarav" in text and "Demo" not in text
    assert "AI interviewer" in text
    assert "Forward Deployed Engineer" in text
    assert "15 minutes" in text
    assert "repeat" in text
    assert "person on the hiring team" in text


def test_no_real_question_before_they_have_spoken() -> None:
    text = opening_instructions(_bp(), "Aarav Demo")  # type: ignore[arg-type]
    assert "ONLY question before the first topic" in text
    assert "Wait for their reply" in text
    assert "Do not repeat the greeting" in text


def test_the_first_question_is_the_planned_one() -> None:
    text = opening_instructions(
        _bp(),  # type: ignore[arg-type]
        "Aarav Demo",
        first_topic="Warm-up: what do you enjoy outside work?",
    )
    assert "Warm-up: what do you enjoy outside work?" in text
    assert "do not call next_topic for it" in text


def test_a_missing_name_does_not_break_the_greeting() -> None:
    assert "Greet them" in opening_instructions(_bp(), "")  # type: ignore[arg-type]
