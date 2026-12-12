"""Vendor adapters.

Each adapter's only job is to turn a prompt into a ``Completion``. Retries,
validation, cost accounting and prompt versioning all live in the gateway, so
adding a provider never means reimplementing that logic.
"""

from __future__ import annotations

import time

import anthropic
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI, Omit, omit

from screening.core.config import settings
from screening.core.errors import LLMError
from screening.llm.base import Completion

# Model families that reject an explicit temperature. Matching on family
# prefixes rather than exact ids so dated snapshots are covered too.
_NO_TEMPERATURE_PREFIXES = ("claude-opus-5", "claude-sonnet-5", "claude-fable-5")


def _rejects_temperature(model: str) -> bool:
    return model.startswith(_NO_TEMPERATURE_PREFIXES)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, client: AsyncAnthropic | None = None) -> None:
        self._client = client or AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value(),
            max_retries=0,  # the gateway owns retry policy
            timeout=180.0,
        )

    async def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        max_output_tokens: int,
        temperature: float,
    ) -> Completion:
        started = time.perf_counter()
        # Claude 5 and later reject `temperature` outright rather than ignoring
        # it, so it has to be omitted rather than merely left at a default.
        requested_temperature: float | anthropic.Omit = (
            anthropic.omit if _rejects_temperature(model) else temperature
        )

        try:
            response = await self._client.messages.create(
                model=model,
                system=system,
                messages=[{"role": "user", "content": user}],
                max_tokens=max_output_tokens,
                temperature=requested_temperature,
            )
        except Exception as exc:
            raise LLMError(f"anthropic call failed: {exc}", model=model) from exc

        # Responses may interleave thinking and tool blocks; only text carries
        # the payload we asked for.
        text = "".join(getattr(block, "text", "") for block in response.content)
        return Completion(
            text=text,
            model=model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
            stop_reason=response.stop_reason,
        )


class OpenAIProvider:
    name = "openai"

    def __init__(self, client: AsyncOpenAI | None = None) -> None:
        self._client = client or AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            max_retries=0,
            timeout=300.0,
        )

    async def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        max_output_tokens: int,
        temperature: float,
    ) -> Completion:
        started = time.perf_counter()
        # Reasoning models reject an explicit temperature; omit it for them
        # rather than maintaining a per-model allowlist that will drift.
        requested_temperature: float | Omit = (
            omit if model.startswith(("gpt-5", "o1", "o3", "o4")) else temperature
        )

        try:
            response = await self._client.responses.create(
                model=model,
                instructions=system,
                input=user,
                max_output_tokens=max_output_tokens,
                temperature=requested_temperature,
            )
        except Exception as exc:
            raise LLMError(f"openai call failed: {exc}", model=model) from exc

        usage = response.usage
        return Completion(
            text=response.output_text or "",
            model=model,
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
            latency_ms=int((time.perf_counter() - started) * 1000),
            stop_reason=response.status,
        )


def provider_for(model: str) -> AnthropicProvider | OpenAIProvider:
    if model.startswith("claude"):
        return AnthropicProvider()
    return OpenAIProvider()


__all__ = ["AnthropicProvider", "OpenAIProvider", "provider_for"]
