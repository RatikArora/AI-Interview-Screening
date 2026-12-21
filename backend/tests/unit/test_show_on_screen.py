"""show_on_screen asks for a spoken turn only when one is owed."""

from __future__ import annotations

import asyncio
from typing import Any

from screening.realtime.interviewer import Interviewer


async def _noop(*_: Any) -> None:
    return None


def _interviewer(shown: list[str]) -> Interviewer:
    async def display(text: str) -> None:
        shown.append(text)

    return Interviewer(
        instructions="x",
        supervisor=object(),  # type: ignore[arg-type]
        elapsed_seconds=lambda: 0,
        on_topic=_noop,
        on_finish=_noop,
        on_display=display,
        on_code=_noop,
    )


def _show(agent: Interviewer, question: str) -> Any:
    tool: Any = agent.show_on_screen
    fn = getattr(tool, "__wrapped__", None) or tool
    try:
        return asyncio.run(fn(None, question))
    except TypeError:
        return asyncio.run(fn(agent, None, question))


def test_no_extra_turn_after_asking_aloud() -> None:
    shown: list[str] = []
    agent = _interviewer(shown)
    agent.candidate_spoke()
    agent.interviewer_spoke()
    assert _show(agent, "What broke first?") is None
    assert shown == ["What broke first?"]


def test_asks_for_a_reply_when_the_call_was_the_whole_response() -> None:
    shown: list[str] = []
    agent = _interviewer(shown)
    agent.interviewer_spoke()
    agent.candidate_spoke()
    result = _show(agent, "What broke first?")
    assert result is not None
    assert "respond" in result
