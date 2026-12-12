"""Object storage: MinIO locally, Cloudflare R2 in production.

Recordings are never proxied through this application. A recruiter is handed a
short-lived presigned URL and their browser fetches the media directly, which
keeps half-hour video files out of the API's memory and off its bandwidth.

Short-lived is the point. A recording of a real person answering questions about
their career should not sit behind a URL that works forever if it is forwarded,
so links expire in minutes and are minted per request — and every mint is
audited.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from screening.core.config import settings
from screening.core.errors import StorageError
from screening.core.logging import get_logger

logger = get_logger(__name__)

# Long enough to start playback and scrub around, short enough that a forwarded
# link is useless by the time it arrives.
PLAYBACK_URL_TTL_SECONDS = 900


@lru_cache(maxsize=1)
def _client() -> Any:
    """One client, reused. Building it per request costs a TLS handshake."""
    return boto3.client(
        "s3",
        endpoint_url=settings.storage_endpoint_url,
        aws_access_key_id=settings.storage_access_key.get_secret_value(),
        aws_secret_access_key=settings.storage_secret_key.get_secret_value(),
        region_name=settings.storage_region,
        # Path style so one configuration covers both MinIO and R2.
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            # Bounded on purpose. botocore's defaults are a 60-second connect,
            # a 60-second read and about five attempts, which are sized for a
            # batch job that must not lose work — not for a request a recruiter
            # is waiting on. With storage unreachable, `list_recordings` sat for
            # six to eight seconds and then 502'd, and because the console opens
            # a drawer by firing this alongside the transcript and the report,
            # every candidate opened held a pending request for that whole time
            # and the console read as "the APIs are slow" when nothing else was
            # above twelve milliseconds.
            #
            # These numbers bound that to roughly two seconds. An outage should
            # surface as a missing recording section, quickly, and the rest of
            # the drawer — which needs no storage at all — should not wait for it.
            connect_timeout=1,
            read_timeout=4,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def interview_prefix(interview_id: str) -> str:
    return f"interviews/{interview_id}/"


def list_recordings(interview_id: str) -> list[str]:
    """Every recorded segment for an interview, oldest first.

    Listing rather than reading the stored key: a resumed interview produces a
    second segment, and the column only holds one. The prefix is derivable from
    the interview id, so the objects are the source of truth.
    """
    try:
        response = _client().list_objects_v2(
            Bucket=settings.storage_bucket, Prefix=interview_prefix(interview_id)
        )
    except (BotoCoreError, ClientError) as exc:
        raise StorageError(f"could not list recordings: {exc}") from exc

    return sorted(item["Key"] for item in response.get("Contents", []) if item.get("Size", 0) > 0)


def playback_url(key: str) -> str:
    """A presigned GET, valid for minutes."""
    try:
        url: str = _client().generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.storage_bucket, "Key": key},
            ExpiresIn=PLAYBACK_URL_TTL_SECONDS,
        )
    except (BotoCoreError, ClientError) as exc:
        raise StorageError(f"could not sign a playback URL: {exc}") from exc
    return url


__all__ = [
    "PLAYBACK_URL_TTL_SECONDS",
    "interview_prefix",
    "list_recordings",
    "playback_url",
]
