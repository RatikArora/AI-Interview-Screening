"""next_topic waits for the candidate to speak."""

from __future__ import annotations

import asyncio
from typing import Any

from screening.realtime.interviewer import Interviewer


class _Supervisor:
    def __init__(self) -> None:
        self.issued = 0

    def held_seconds(self, elapsed: int) -> int:
        return 0

    def remaining_seconds(self, elapsed: int) -> int:
        return 600

    def next_topic(self, elapsed: int) -> Any:
        self.issued += 1
        return None


async def _noop(*_: Any) -> None:
    return None


def _interviewer(sup: _Supervisor) -> Interviewer:
    return Interviewer(
        instructions="x",
        supervisor=sup,  # type: ignore[arg-type]
        elapsed_seconds=lambda: 0,
        on_topic=_noop,
        on_finish=_noop,
        on_display=_noop,
        on_code=_noop,
    )


def _call(agent: Interviewer) -> str:
    tool: Any = agent.next_topic
    fn = getattr(tool, "__wrapped__", None) or tool
    try:
        return str(asyncio.run(fn(None)))
    except TypeError:
        return str(asyncio.run(fn(agent, None)))


def test_refuses_before_the_candidate_has_spoken() -> None:
    sup = _Supervisor()
    agent = _interviewer(sup)
    assert "Not yet" in _call(agent)
    assert sup.issued == 0


def test_moves_on_once_they_have_spoken() -> None:
    sup = _Supervisor()
    agent = _interviewer(sup)
    agent.candidate_spoke()
    _call(agent)
    assert sup.issued == 1
