"""A candidate gets exactly one interviewer, and is never left without one."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from livekit import api

from screening.core.config import settings
from screening.services.interviews import livekit as service


class _Client:
    def __init__(self, *, age: float | None, agent_present: bool) -> None:
        self.created = 0
        self.deleted: list[str] = []
        self._age, self._agent_present = age, agent_present
        self.room = self
        self.agent_dispatch = self

    async def create_room(self, _: Any) -> None: ...

    async def aclose(self) -> None: ...

    async def list_dispatch(self, _: str) -> list[Any]:
        if self._age is None:
            return []
        created_at = int((time.time() - self._age) * 1e9)
        return [
            SimpleNamespace(
                id="old",
                agent_name=settings.livekit_agent_name,
                state=SimpleNamespace(created_at=created_at),
            )
        ]

    async def list_participants(self, _: Any) -> Any:
        kinds = [api.ParticipantInfo.Kind.STANDARD]
        if self._agent_present:
            kinds.append(api.ParticipantInfo.Kind.AGENT)
        return SimpleNamespace(participants=[SimpleNamespace(kind=k) for k in kinds])

    async def delete_dispatch(self, dispatch_id: str, _: str) -> None:
        self.deleted.append(dispatch_id)

    async def create_dispatch(self, _: Any) -> None:
        self.created += 1


@pytest.mark.parametrize(
    ("age", "agent_present", "created", "deleted"),
    [
        (None, False, 1, []),  # first join
        (5, False, 0, []),  # reload while the interviewer is on its way
        (600, True, 0, []),  # reload mid-interview
        (600, False, 1, ["old"]),  # refused by the worker, or it died
    ],
)
def test_one_interviewer_and_never_none(
    monkeypatch: pytest.MonkeyPatch,
    age: float | None,
    agent_present: bool,
    created: int,
    deleted: list[str],
) -> None:
    client = _Client(age=age, agent_present=agent_present)
    monkeypatch.setattr(service, "_client", lambda: client)
    asyncio.run(service.ensure_interviewer_dispatched("i"))
    assert (client.created, client.deleted) == (created, deleted)
