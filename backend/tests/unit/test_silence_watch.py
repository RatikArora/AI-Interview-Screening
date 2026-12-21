"""The interviewer breaks silences, and keeps trying until it is heard."""

from __future__ import annotations

from screening.realtime.silence import Nudge, SilenceWatch


def _after_question(now: float = 0.0) -> SilenceWatch:
    watch = SilenceWatch(now)
    watch.agent_state("speaking", now)
    watch.agent_state("listening", now)
    return watch


def test_waits_before_checking_in() -> None:
    watch = _after_question()
    assert watch.due(19.0) is None
    assert watch.due(20.0) is Nudge.CHECK_IN


def test_never_talks_over_anyone() -> None:
    watch = _after_question()
    watch.user_state("speaking", 5.0)
    assert watch.due(60.0) is None


def test_retries_a_check_in_that_was_never_heard() -> None:
    watch = _after_question()
    assert watch.due(20.0) is Nudge.CHECK_IN
    assert watch.due(25.0) is None
    assert watch.due(30.0) is Nudge.CHECK_IN


def test_gives_up_after_unanswered_check_ins_are_heard() -> None:
    watch = _after_question()
    now = 0.0
    for _ in range(3):
        now += 20.0
        assert watch.due(now) is Nudge.CHECK_IN
        watch.agent_state("speaking", now)
        watch.agent_state("listening", now)
    assert watch.due(now + 60.0) is None


def test_an_answer_resets_the_count() -> None:
    watch = _after_question()
    assert watch.due(20.0) is Nudge.CHECK_IN
    watch.agent_state("speaking", 20.0)
    watch.agent_state("listening", 22.0)
    watch.user_state("speaking", 23.0)
    watch.user_state("listening", 30.0)
    assert watch.due(49.0) is None
    assert watch.due(50.0) is Nudge.CHECK_IN


def test_recovers_quickly_after_the_model_fails() -> None:
    watch = _after_question()
    watch.model_failed(10.0)
    assert watch.due(12.0) is Nudge.RECOVER
    watch.agent_state("speaking", 13.0)
    watch.agent_state("listening", 18.0)
    assert watch.due(25.0) is None


def test_a_failing_model_is_not_hammered() -> None:
    watch = _after_question()
    asked = 0
    now = 10.0
    while now < 300.0:
        watch.model_failed(now)
        if watch.due(now) is not None:
            asked += 1
        now += 1.0
    assert asked <= 4
