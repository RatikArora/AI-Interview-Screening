"""Are the keys this deployment depends on actually working right now?

A revoked or expired key used to surface only when an interview failed. This
asks each provider a free question (list models, list rooms) and reports the
answer on the Operations page. Results are cached for a few minutes so the
page's refresh loop does not turn into a stream of provider calls.

A failing check is also filed as an issue, so it appears in the same list as
everything else that is wrong.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Literal

import httpx
from livekit import api

from screening.core.config import settings
from screening.core.logging import get_logger
from screening.services.issues import classify_provider_error, record_issue

logger = get_logger(__name__)

CACHE_SECONDS = 300.0
TIMEOUT_SECONDS = 8.0

State = Literal["ok", "failing", "not_configured"]


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    name: str
    state: State
    detail: str


_cache: tuple[float, list[ProviderHealth]] | None = None
_lock = asyncio.Lock()


async def _http_check(name: str, url: str, headers: dict[str, str]) -> ProviderHealth:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return ProviderHealth(name, "failing", f"unreachable: {type(exc).__name__}")
    if response.status_code == 200:
        return ProviderHealth(name, "ok", "key accepted")
    body = response.text[:300]
    return ProviderHealth(name, "failing", f"HTTP {response.status_code}: {body}")


async def _check_openai() -> ProviderHealth:
    key = settings.openai_api_key.get_secret_value()
    if not key:
        return ProviderHealth("OpenAI", "not_configured", "no key set")
    return await _http_check(
        "OpenAI", "https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}
    )


async def _check_anthropic() -> ProviderHealth:
    key = settings.anthropic_api_key.get_secret_value()
    if not key:
        return ProviderHealth("Anthropic", "not_configured", "no key set")
    return await _http_check(
        "Anthropic",
        "https://api.anthropic.com/v1/models?limit=1",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
    )


async def _check_livekit() -> ProviderHealth:
    client = api.LiveKitAPI(
        url=settings.livekit_url,
        api_key=settings.livekit_api_key.get_secret_value(),
        api_secret=settings.livekit_api_secret.get_secret_value(),
    )
    try:
        await asyncio.wait_for(
            client.room.list_rooms(api.ListRoomsRequest()), timeout=TIMEOUT_SECONDS
        )
    except Exception as exc:
        return ProviderHealth("LiveKit", "failing", f"{type(exc).__name__}: {exc}"[:300])
    finally:
        await client.aclose()
    return ProviderHealth("LiveKit", "ok", "server reachable, key accepted")


async def provider_health(*, refresh: bool = False) -> list[ProviderHealth]:
    """Every provider's current state, from cache unless it is stale."""
    global _cache
    async with _lock:
        if not refresh and _cache is not None and time.monotonic() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
        results = list(await asyncio.gather(_check_openai(), _check_anthropic(), _check_livekit()))
        _cache = (time.monotonic(), results)

    for result in results:
        if result.state == "failing":
            kind = (
                "livekit_unreachable"
                if result.name == "LiveKit"
                else classify_provider_error(result.detail)
            )
            await record_issue(kind, f"{result.name}: {result.detail}")
    return results


__all__ = ["ProviderHealth", "provider_health"]
