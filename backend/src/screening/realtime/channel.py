"""What the candidate's screen is told, and what it may ask for.

The candidate's browser is never given the blueprint. It contains every
question, and a candidate who could read ahead would be sitting a different
interview from everyone else. So the screen learns about a question at the
moment it is asked, over LiveKit's data channel, and never a moment earlier.

That constraint shapes the payloads below: each one describes the present, not
the plan. Section 3 of 5 is fine to send; the title of section 4 is not.

Messages are JSON with a ``type``. Adding a field is safe — a client that does
not know it ignores it — so this is versioned by tolerance rather than by a
version number.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from livekit import rtc

from screening.core.logging import get_logger
from screening.schemas.blueprint import CodeSnippet

logger = get_logger(__name__)

TOPIC = "interview"

# What the candidate is told a section is called.
#
# Never the blueprint's own section title. Those are written for the people
# building the interview and read like it — "SCRIBE at KreoHealth: what he
# actually built" is a note about the candidate, in the third person, and
# putting it on their screen is both jarring and a leak of our working notes.
# The kind is a fact about the interview's shape, which is the part they are
# entitled to see.
_SECTION_LABELS = {
    "opening": "Getting started",
    "experience_deep_dive": "Your experience",
    "competency_probe": "How you work",
    "role_specific": "The role",
    "behavioural": "Working with others",
    "candidate_questions": "Your questions",
    "closing": "Wrapping up",
}


def section_label(kind: str) -> str:
    return _SECTION_LABELS.get(kind, "This section")


class Outbound(StrEnum):
    """Backend to browser."""

    # Where the interview is: heading and progress only. What the candidate
    # reads comes from DISPLAY, chosen by the interviewer itself.
    SECTION = "section"
    # Text the interviewer put on screen mid-conversation, in its own words.
    DISPLAY = "display"
    # A file of the candidate's own code, shown when the interviewer decides to
    # talk about it rather than because a script said so.
    CODE = "code"
    # What the interviewer actually just said. Replaces the old caption strip:
    # the interviewer now phrases each question itself, so the prepared wording
    # on screen never matched the words in the candidate's ears — they reported
    # reading one question while being asked another.
    SPOKEN = "spoken"
    # Speaking / listening / idle, so the presence animation is driven by what
    # is actually happening rather than by a timer in the browser.
    PRESENCE = "presence"
    STATUS = "status"


class Inbound(StrEnum):
    """Browser to backend. Deliberately tiny.

    Nothing here steers the interview — that is the interviewer's job alone.
    These are observations the browser is the only one able to make.

    The focus pair is split into two messages rather than one carrying a
    boolean, so this stays a fixed vocabulary of bare strings and the parser
    never has to trust a candidate-supplied value.
    """

    # Only the scripted path acts on this; the conversational interviewer is
    # simply asked out loud.
    REPEAT = "repeat"
    # The candidate's tab went to the background, and came back. Recorded, never
    # acted on: a dropped notification and a second monitor look identical from
    # here, so this is evidence for a person to read, not a verdict.
    FOCUS_LOST = "focus_lost"
    FOCUS_RETURNED = "focus_returned"


class CandidateChannel:
    """Publishes to the candidate's screen. Failures are logged, never raised.

    A screen that misses an update is a degraded interview; an interview that
    ends because a data packet did not send is a wasted one. The candidate can
    always still hear the question.
    """

    def __init__(self, room: rtc.Room) -> None:
        self._room = room

    async def section(
        self,
        *,
        section_index: int,
        section_title: str,
        total_sections: int,
        remaining_seconds: int,
    ) -> None:
        """Where the interview has got to. Carries no question text."""
        await self._send(
            {
                "type": Outbound.SECTION.value,
                # 1-based: this is read by a person, not indexed by a machine.
                "section": section_index + 1,
                "section_title": section_title,
                "total_sections": total_sections,
                "remaining_seconds": remaining_seconds,
            }
        )

    async def display(self, text: str) -> None:
        """Put something on the candidate's screen, chosen by the interviewer."""
        await self._send({"type": Outbound.DISPLAY.value, "text": text})

    async def code(self, snippet: CodeSnippet) -> None:
        """Show a file the candidate wrote."""
        await self._send(
            {
                "type": Outbound.CODE.value,
                "language": snippet.language,
                "repository": snippet.repository,
                "path": snippet.path,
                "url": snippet.url,
                "start_line": snippet.start_line,
                "content": snippet.content,
            }
        )

    async def spoken(self, text: str) -> None:
        """The sentence the interviewer just said, as it was actually said."""
        await self._send({"type": Outbound.SPOKEN.value, "text": text})

    async def presence(self, state: str) -> None:
        """One of: speaking, listening, idle."""
        await self._send({"type": Outbound.PRESENCE.value, "state": state})

    async def status(self, phase: str, *, remaining_seconds: int | None = None) -> None:
        await self._send(
            {
                "type": Outbound.STATUS.value,
                "phase": phase,
                "remaining_seconds": remaining_seconds,
            }
        )

    async def _send(self, payload: dict[str, Any]) -> None:
        try:
            await self._room.local_participant.publish_data(
                json.dumps(payload), reliable=True, topic=TOPIC
            )
        except Exception as exc:
            logger.warning(
                "candidate_channel_send_failed", type=payload.get("type"), error=str(exc)
            )


def parse_inbound(data: bytes) -> Inbound | None:
    """Read a message from the browser. Anything unrecognised is discarded.

    This is the one place candidate-controlled bytes enter the interview loop,
    so it accepts a fixed vocabulary and nothing else.
    """
    try:
        payload = json.loads(data.decode("utf-8"))
        return Inbound(payload["type"])
    except ValueError, KeyError, UnicodeDecodeError, TypeError:
        return None


__all__ = ["TOPIC", "CandidateChannel", "Inbound", "Outbound", "parse_inbound"]
