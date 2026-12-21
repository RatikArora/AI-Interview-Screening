"""Moving to the previewed topic costs no reply round trip, and is never silent."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from screening.domain.supervisor import Topic
from screening.realtime import interviewer as interviewer_module
from screening.realtime.interviewer import Interviewer


def _topic(qid: str) -> Topic:
    return Topic(
        question_id=qid,
        section_id="s1",
        section_index=0,
        section_title="Section",
        total_sections=1,
        text=f"Question {qid}",
        intent="intent",
        grounding=None,
        snippet_id=None,
        target_seconds=60,
        is_candidate_questions=False,
    )


class _Supervisor:
    def __init__(self, ids: list[str]) -> None:
        self.queue = [_topic(i) for i in ids]
        self.current: Topic | None = None

    def held_seconds(self, elapsed: int) -> int:
        return 0

    def remaining_seconds(self, elapsed: int) -> int:
        return 600

    def peek(self, elapsed: int) -> Topic | None:
        return self.queue[0] if self.queue else None

    def next_topic(self, elapsed: int) -> Topic | None:
        self.current = self.queue.pop(0) if self.queue else None
        return self.current


async def _noop(*_: Any) -> None:
    return None


def _interviewer(sup: _Supervisor, unspoken: list[str]) -> Interviewer:
    async def on_unspoken(brief: str) -> None:
        unspoken.append(brief)

    return Interviewer(
        instructions="x",
        supervisor=sup,  # type: ignore[arg-type]
        elapsed_seconds=lambda: 0,
        on_topic=_noop,
        on_finish=_noop,
        on_display=_noop,
        on_code=_noop,
        on_unspoken_topic=on_unspoken,
    )


async def _next(agent: Interviewer) -> Any:
    tool: Any = agent.next_topic
    fn = getattr(tool, "__wrapped__", None) or tool
    try:
        return await fn(None)
    except TypeError:
        return await fn(agent, None)


def test_each_topic_previews_the_next() -> None:
    agent = _interviewer(_Supervisor(["a", "b"]), [])
    brief = asyncio.run(agent.issue_first_topic())
    assert brief is not None
    assert "Cover this now: Question a" in brief
    assert "Up next (do not ask it yet)" in brief
    assert "Topic: Question b" in brief


def test_moving_to_the_preview_needs_no_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(interviewer_module, "UNSPOKEN_TOPIC_SECONDS", 0.01)
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b"]), unspoken)

    async def run() -> Any:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        result = await _next(agent)
        agent.interviewer_spoke()
        await asyncio.sleep(0.05)
        return result

    assert asyncio.run(run()) is None
    assert unspoken == []


def test_a_silent_move_is_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(interviewer_module, "UNSPOKEN_TOPIC_SECONDS", 0.01)
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b"]), unspoken)

    async def run() -> None:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        await _next(agent)
        await asyncio.sleep(0.05)

    asyncio.run(run())
    assert len(unspoken) == 1
    assert "Question b" in unspoken[0]


def test_a_different_topic_is_sent_with_a_reply() -> None:
    sup = _Supervisor(["a", "b", "c"])
    agent = _interviewer(sup, [])

    async def run() -> Any:
        await agent.issue_first_topic()
        sup.queue.pop(0)  # "b" was shed for time after it was previewed
        agent.candidate_spoke()
        return await _next(agent)

    result = asyncio.run(run())
    assert "Question c" in result
    assert "replaces" in result


def test_an_early_finish_is_challenged_once() -> None:
    finished: list[str] = []

    async def on_finish(reason: str) -> None:
        finished.append(reason)

    agent = Interviewer(
        instructions="x",
        supervisor=_Supervisor(["a", "b"]),  # type: ignore[arg-type]
        elapsed_seconds=lambda: 0,
        on_topic=_noop,
        on_finish=on_finish,
        on_display=_noop,
        on_code=_noop,
    )
    tool: Any = agent.finish_interview
    fn = getattr(tool, "__wrapped__", None) or tool

    async def finish() -> Any:
        try:
            return await fn(None, "done")
        except TypeError:
            return await fn(agent, None, "done")

    assert "Not finished" in asyncio.run(finish())
    assert finished == []
    assert asyncio.run(finish()) is None
    assert finished == ["done"]


async def _show(agent: Interviewer, question: str) -> Any:
    tool: Any = agent.show_on_screen
    fn = getattr(tool, "__wrapped__", None) or tool
    try:
        return await fn(None, question)
    except TypeError:
        return await fn(agent, None, question)


def test_an_acknowledgement_alone_does_not_count_as_asking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(interviewer_module, "DISPLAY_GRACE_SECONDS", 0.01)
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b", "c"]), unspoken)

    async def run() -> Any:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        assert await _next(agent) is None
        agent.interviewer_state("speaking")
        agent.interviewer_said("That's a great example.")
        agent.interviewer_state("listening")
        await asyncio.sleep(0.05)
        agent.candidate_spoke()
        return await _next(agent)

    again = asyncio.run(run())
    assert len(unspoken) == 1
    assert str(again).startswith("Not yet")


def test_a_displayed_question_counts_as_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(interviewer_module, "DISPLAY_GRACE_SECONDS", 0.01)
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b", "c"]), unspoken)

    async def run() -> Any:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        assert await _next(agent) is None
        agent.interviewer_state("speaking")
        await _show(agent, "Question b?")
        agent.interviewer_state("listening")
        await asyncio.sleep(0.05)
        agent.candidate_spoke()
        return await _next(agent)

    assert asyncio.run(run()) is None
    assert unspoken == []


def test_a_question_asked_aloud_counts_as_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(interviewer_module, "DISPLAY_GRACE_SECONDS", 0.01)
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b", "c"]), unspoken)

    async def run() -> Any:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        assert await _next(agent) is None
        agent.interviewer_state("speaking")
        agent.interviewer_said("Nice. So what was the hardest part of that?")
        agent.interviewer_state("listening")
        await asyncio.sleep(0.05)
        agent.candidate_spoke()
        return await _next(agent)

    assert asyncio.run(run()) is None
    assert unspoken == []


def test_a_question_shown_before_moving_counts_as_asked() -> None:
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b", "c"]), unspoken)

    async def run() -> Any:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        await _show(agent, "Question b?")
        assert await _next(agent) is None
        agent.candidate_spoke()
        return await _next(agent)

    assert asyncio.run(run()) is None


def test_a_wordless_move_on_a_pipeline_voice_is_answered_at_once() -> None:
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b", "c"]), unspoken)

    async def run() -> tuple[Any, Any]:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        agent._reply_has_words = False
        wordless = await _next(agent)
        agent.candidate_spoke()
        agent._reply_has_words = True
        return wordless, await _next(agent)

    wordless, spoken = asyncio.run(run())
    assert "Question b" in wordless
    assert spoken is None


def test_a_pipeline_voice_is_not_asked_to_repeat_words_not_yet_audible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its tools run once the reply is written, seconds before it is heard."""
    monkeypatch.setattr(interviewer_module, "UNSPOKEN_TOPIC_SECONDS", 0.01)
    unspoken: list[str] = []
    agent = _interviewer(_Supervisor(["a", "b"]), unspoken)

    async def run() -> tuple[Any, Any]:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        agent._reply_has_words = True
        moved = await _next(agent)
        await asyncio.sleep(0.05)
        shown = await _show(agent, "Question b?")
        return moved, shown

    assert asyncio.run(run()) == (None, None)
    assert unspoken == []


def test_a_wordless_display_on_a_pipeline_voice_still_needs_a_reply() -> None:
    agent = _interviewer(_Supervisor(["a", "b"]), [])

    async def run() -> Any:
        await agent.issue_first_topic()
        agent.candidate_spoke()
        agent._reply_has_words = False
        return await _show(agent, "Question a?")

    assert "aloud" in asyncio.run(run())
