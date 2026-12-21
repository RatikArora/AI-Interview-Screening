"""Getting an interviewer and a candidate into the same room.

Dispatch happens when the candidate joins, not when the interview is created.
An agent dispatched hours early would join an empty room, sit alone, and be
closed by LiveKit's empty-room timeout long before anyone arrived.

The room name is derived from the interview id rather than generated, which is
what makes rejoining after a dropped connection land in the same room instead of
starting a second interview somewhere else.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta

from livekit import api

from screening.core.config import settings
from screening.core.errors import RealtimeError
from screening.core.logging import get_logger

logger = get_logger(__name__)

# How long a candidate's room token stays valid. Generous: it covers the
# interview plus a reconnect, and the token grants nothing beyond this one room.
TOKEN_TTL = timedelta(hours=2)

# Long enough that the interviewer waiting for a candidate who is still reading
# the consent screen does not have the room closed underneath it.
EMPTY_ROOM_TIMEOUT_SECONDS = 15 * 60
# Seconds the room survives after the last participant leaves, so a candidate
# whose connection drops rejoins the interview already in progress.
DEPARTURE_TIMEOUT_SECONDS = 120
# How long a dispatched interviewer has to appear before it is taken as lost.
# As long as a worker is allowed for starting a job, so that a slow start is
# never answered with a second interviewer.
INTERVIEWER_ARRIVAL_SECONDS = 60


def room_name_for(interview_id: str) -> str:
    return f"interview-{interview_id}"


def _client() -> api.LiveKitAPI:
    if not settings.livekit_url:
        raise RealtimeError("LIVEKIT_URL is not configured")
    return api.LiveKitAPI(
        url=settings.livekit_url,
        api_key=settings.livekit_api_key.get_secret_value(),
        api_secret=settings.livekit_api_secret.get_secret_value(),
    )


async def _interviewer_expected(
    client: api.LiveKitAPI, room: str, dispatches: list[api.AgentDispatch]
) -> bool:
    """Is an interviewer in the room, or still within its time to arrive?"""
    newest = max(d.state.created_at for d in dispatches) / 1e9
    if time.time() - newest < INTERVIEWER_ARRIVAL_SECONDS:
        return True
    present = await client.room.list_participants(api.ListParticipantsRequest(room=room))
    return any(p.kind == api.ParticipantInfo.Kind.AGENT for p in present.participants)


async def ensure_interviewer_dispatched(interview_id: str) -> str:
    """Put exactly one interviewer in this interview's room. Returns the room name.

    Checked rather than fired blindly: a candidate who reloads the page would
    otherwise get a second interviewer dispatched into the same room, and two
    agents reading the same script aloud is the worst failure this system has.
    """
    room = room_name_for(interview_id)
    client = _client()
    try:
        # Created explicitly rather than implicitly on first join: listing
        # dispatches for a room that does not exist is a 404, and only an
        # explicit room can carry the timeouts that keep it alive through a
        # candidate's reconnect. Creating an existing room returns it unchanged.
        await client.room.create_room(
            api.CreateRoomRequest(
                name=room,
                empty_timeout=EMPTY_ROOM_TIMEOUT_SECONDS,
                departure_timeout=DEPARTURE_TIMEOUT_SECONDS,
                max_participants=2,
            )
        )

        # Matched on agent_name, not merely on "a dispatch exists": creating a
        # room registers a blank dispatch record of its own, and counting that
        # as an interviewer means never dispatching the real one.
        existing = await client.agent_dispatch.list_dispatch(room)
        ours = [d for d in existing if d.agent_name == settings.livekit_agent_name]
        if ours:
            if await _interviewer_expected(client, room, ours):
                logger.info("interviewer_already_dispatched", interview_id=interview_id, room=room)
                return room
            # Refused by every worker, or its process died: the record outlives
            # both, and trusting it left a rejoining candidate alone for good.
            logger.warning("interviewer_missing", interview_id=interview_id, room=room)
            for dispatch in ours:
                await client.agent_dispatch.delete_dispatch(dispatch.id, room)

        # Metadata is the only channel the worker has for learning which
        # interview it is conducting; see realtime/worker.py.
        await client.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=settings.livekit_agent_name,
                room=room,
                metadata=json.dumps({"interview_id": interview_id}),
            )
        )
    except Exception as exc:
        raise RealtimeError(f"could not dispatch the interviewer: {exc}") from exc
    finally:
        await client.aclose()

    logger.info("interviewer_dispatched", interview_id=interview_id, room=room)
    return room


def candidate_token(*, interview_id: str, candidate_name: str) -> str:
    """Mint a room token scoped to one candidate in one room.

    No room_create, no room_admin, no room_list: a leaked candidate token must
    be useless anywhere except the interview it was minted for.
    """
    room = room_name_for(interview_id)
    return (
        api.AccessToken(
            settings.livekit_api_key.get_secret_value(),
            settings.livekit_api_secret.get_secret_value(),
        )
        .with_identity(f"candidate-{interview_id}")
        .with_name(candidate_name)
        .with_ttl(TOKEN_TTL)
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )


__all__ = ["TOKEN_TTL", "candidate_token", "ensure_interviewer_dispatched", "room_name_for"]
