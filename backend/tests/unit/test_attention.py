"""Folding browser focus events into something a recruiter can read.

These arrive from an untrusted page: a tab switch fires both `visibilitychange`
and `blur`, an app switch fires only `blur`, and a candidate who walks off sends
no return at all. Every one of those has to fold to a number that is not a lie.
"""

from __future__ import annotations

from screening.api.routers.recruiter import fold_attention
from screening.schemas.transcript import EventType

LOST = EventType.FOCUS_LOST.value
BACK = EventType.FOCUS_RETURNED.value
ASKED = EventType.QUESTION_ASKED.value
STARTED = EventType.ANSWER_STARTED.value


def test_a_clean_away_and_back_is_counted_once() -> None:
    got = fold_attention([(LOST, 10_000, None), (BACK, 25_000, None)], 600)
    assert got.focus_lost_count == 1
    assert got.focus_lost_seconds == 15


def test_a_doubled_blur_is_still_one_departure() -> None:
    """Switching tabs fires visibilitychange AND blur; that is one leaving."""
    got = fold_attention([(LOST, 10_000, None), (LOST, 10_050, None), (BACK, 30_000, None)], 600)
    assert got.focus_lost_count == 1
    assert got.focus_lost_seconds == 20


def test_leaving_and_never_returning_runs_to_the_end_of_the_interview() -> None:
    """The case that matters most, and the one that used to score zero.

    With the gap measured to the last event, a FOCUS_LOST that IS the last event
    subtracted its own timestamp from itself.
    """
    got = fold_attention([(ASKED, 5_000, "q1"), (LOST, 60_000, None)], 600)
    assert got.focus_lost_count == 1
    assert got.focus_lost_seconds == 540


def test_a_return_with_no_matching_departure_is_ignored() -> None:
    got = fold_attention([(BACK, 9_000, None)], 600)
    assert got.focus_lost_count == 0
    assert got.focus_lost_seconds == 0


def test_repeated_trips_all_add_up() -> None:
    got = fold_attention(
        [
            (LOST, 10_000, None),
            (BACK, 20_000, None),
            (LOST, 40_000, None),
            (BACK, 55_000, None),
        ],
        600,
    )
    assert got.focus_lost_count == 2
    assert got.focus_lost_seconds == 25


def test_the_longest_think_is_measured_from_the_question() -> None:
    got = fold_attention(
        [
            (ASKED, 1_000, "q1"),
            (STARTED, 6_000, "q1"),
            (ASKED, 20_000, "q2"),
            (STARTED, 42_000, "q2"),
        ],
        600,
    )
    assert got.longest_pause_seconds == 22
    assert got.longest_pause_question_id == "q2"


def test_an_answer_for_a_question_never_asked_is_skipped() -> None:
    got = fold_attention([(STARTED, 9_000, "ghost")], 600)
    assert got.longest_pause_seconds == 0
    assert got.longest_pause_question_id is None


def test_no_events_and_no_duration_is_all_zeroes() -> None:
    got = fold_attention([], None)
    assert got.focus_lost_count == 0
    assert got.focus_lost_seconds == 0
    assert got.longest_pause_seconds == 0


def test_an_unfinished_interview_falls_back_to_the_last_event() -> None:
    """duration_seconds is null until the interview is persisted."""
    got = fold_attention([(LOST, 10_000, None), (ASKED, 70_000, "q1")], None)
    assert got.focus_lost_seconds == 60
