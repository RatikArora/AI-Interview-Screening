"""The single entry point for every model call.

Ground rule 4 lives here: no model output is trusted. A response is parsed into
its Pydantic contract, and a failure is fed back to the model as a repair turn
rather than being coerced, patched, or waved through. If it still will not
conform, the job fails loudly — a half-valid blueprint is worse than none,
because it reaches a candidate before anyone notices.
"""

from __future__ import annotations

import asyncio
import json
import re

from pydantic import BaseModel, ValidationError

from screening.core.errors import LLMError, LLMSchemaError
from screening.core.logging import get_logger
from screening.llm.base import CallRecord, CostBudget
from screening.llm.models import DEFAULT_MAX_OUTPUT_TOKENS, Tier, resolve
from screening.llm.pricing import estimate_cost_usd, price_for
from screening.llm.providers import provider_for
from screening.services.issues import classify_provider_error, record_issue

logger = get_logger(__name__)

MAX_ATTEMPTS = 3
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


def extract_json(text: str) -> str:
    """Pull a JSON document out of a model response.

    Models wrap JSON in prose or code fences often enough that failing on it
    would waste a retry on a purely cosmetic problem.
    """
    stripped = _FENCE.sub("", text).strip()
    if stripped.startswith(("{", "[")):
        return stripped
    start = min(
        (i for i in (stripped.find("{"), stripped.find("[")) if i != -1),
        default=-1,
    )
    if start == -1:
        raise LLMSchemaError("response contained no JSON document")
    closing = "}" if stripped[start] == "{" else "]"
    end = stripped.rfind(closing)
    if end <= start:
        raise LLMSchemaError("response contained an unterminated JSON document")
    return stripped[start : end + 1]


def schema_instructions(model_cls: type[BaseModel]) -> str:
    """Schema block appended to the user prompt.

    Requesting JSON in the prompt rather than using provider-native structured
    output keeps one code path across Anthropic and OpenAI. Since every response
    is validated and repaired anyway, native modes would remove no risk.
    """
    return (
        "Respond with a single JSON document and nothing else — no prose, no "
        "markdown fences, no commentary.\n\nIt must validate against this JSON "
        f"Schema:\n{json.dumps(model_cls.model_json_schema(), indent=2)}"
    )


# Substrings that mark a failure as worth asking again. Deliberately a
# denylist of *retryable* things rather than an allowlist: a malformed request
# or a bad key fails identically on every attempt and should surface at once,
# while these are the ones that come good on a second try.
_TRANSIENT_MARKERS = (
    "timed out",
    "timeout",
    "connection",
    "overloaded",
    "rate limit",
    "429",
    "500",
    "502",
    "503",
    "504",
    "temporarily",
    "interrupted",
)
TRANSIENT_BACKOFF_SECONDS = 2.0


def _is_transient(exc: LLMError) -> bool:
    lowered = str(exc).lower()
    return any(marker in lowered for marker in _TRANSIENT_MARKERS)


async def generate_structured[T: BaseModel](
    model_cls: type[T],
    *,
    system: str,
    user: str,
    purpose: str,
    prompt_version: str,
    budget: CostBudget,
    tier: Tier,
    max_output_tokens: int | None = None,
    temperature: float = 0.3,
) -> tuple[T, CallRecord]:
    """Call a model and return a validated instance of ``model_cls``.

    The caller names a tier, not a model. Output is always bounded, defaulting
    to the tier's ceiling, so no agent can issue an unbounded generation.
    """
    model = resolve(tier)
    max_output_tokens = max_output_tokens or DEFAULT_MAX_OUTPUT_TOKENS[tier]
    provider = provider_for(model)
    if price_for(model) is None:
        logger.warning("model_not_priced", model=model, purpose=purpose)

    record = CallRecord(
        purpose=purpose, provider=provider.name, model=model, prompt_version=prompt_version
    )
    # Registered before the first attempt and mutated in place, so the ledger
    # holds it even if this call raises.
    budget.records.append(record)
    prompt = f"{user}\n\n{schema_instructions(model_cls)}"
    last_error: str | None = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        budget.check()
        record.attempts = attempt

        try:
            completion = await provider.complete(
                model=model,
                system=system,
                user=prompt,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
            )
        except LLMError as exc:
            # A dropped connection is not a bad answer, so it does not consume
            # a repair attempt's worth of prompt rewriting — it is simply asked
            # again. Preparation used to die outright on a provider timeout,
            # having already paid for every other agent in the run.
            last_error = str(exc)
            record.repairs.append(last_error[:500])
            if not _is_transient(exc) or attempt == MAX_ATTEMPTS:
                record.status = "provider_error"
                record.error = last_error
                await record_issue(
                    classify_provider_error(last_error),
                    f"{provider.name} / {model} ({purpose}): {last_error}",
                    detail={"purpose": purpose, "model": model, "attempts": attempt},
                )
                raise
            logger.warning(
                "llm_call_transient_failure",
                purpose=purpose,
                model=model,
                attempt=attempt,
                error=last_error[:300],
            )
            await asyncio.sleep(TRANSIENT_BACKOFF_SECONDS * attempt)
            continue

        cost = estimate_cost_usd(model, completion.input_tokens, completion.output_tokens)
        budget.charge(cost)
        record.input_tokens += completion.input_tokens
        record.output_tokens += completion.output_tokens
        record.cost_usd += cost
        record.latency_ms += completion.latency_ms

        try:
            parsed = model_cls.model_validate_json(extract_json(completion.text))
        except (ValidationError, LLMSchemaError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            record.repairs.append(last_error[:500])
            logger.warning(
                "llm_output_invalid",
                purpose=purpose,
                model=model,
                attempt=attempt,
                error=last_error[:300],
            )
            await record_issue(
                "llm_output_invalid",
                f"{purpose} on {model}: the model's JSON did not match the schema",
                severity="warning",
                detail={"attempt": attempt, "error": last_error[:500]},
            )
            if attempt == MAX_ATTEMPTS:
                break
            # Show the model exactly what it produced and exactly what broke.
            prompt = (
                f"{user}\n\n{schema_instructions(model_cls)}\n\n"
                "Your previous response was rejected. Return corrected JSON.\n"
                f"Previous response:\n{completion.text[:4000]}\n\n"
                f"Validation errors:\n{last_error[:2000]}"
            )
            continue

        logger.info(
            "llm_call_ok",
            purpose=purpose,
            model=model,
            attempts=attempt,
            cost_usd=round(record.cost_usd, 5),
            latency_ms=record.latency_ms,
        )
        return parsed, record

    record.status = "schema_error"
    record.error = last_error
    await record_issue(
        "llm_output_rejected",
        f"{purpose} on {model}: output failed validation after {MAX_ATTEMPTS} attempts",
        detail={"error": (last_error or "")[:500]},
    )
    raise LLMSchemaError(
        f"{purpose}: model output failed validation after {MAX_ATTEMPTS} attempts",
        model=model,
        last_error=(last_error or "")[:500],
    )


async def generate_text(
    *,
    system: str,
    user: str,
    purpose: str,
    prompt_version: str,
    budget: CostBudget,
    tier: Tier,
    max_output_tokens: int | None = None,
    temperature: float = 0.4,
) -> tuple[str, CallRecord]:
    """Unstructured generation, for the rare case where prose is the output."""
    model = resolve(tier)
    max_output_tokens = max_output_tokens or DEFAULT_MAX_OUTPUT_TOKENS[tier]
    provider = provider_for(model)
    record = CallRecord(
        purpose=purpose, provider=provider.name, model=model, prompt_version=prompt_version
    )
    budget.records.append(record)
    budget.check()
    try:
        completion = await provider.complete(
            model=model,
            system=system,
            user=user,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
        )
    except LLMError as exc:
        record.status = "provider_error"
        record.error = str(exc)
        await record_issue(
            classify_provider_error(str(exc)),
            f"{provider.name} / {model} ({purpose}): {exc}",
            detail={"purpose": purpose, "model": model},
        )
        raise
    cost = estimate_cost_usd(model, completion.input_tokens, completion.output_tokens)
    budget.charge(cost)
    record.input_tokens = completion.input_tokens
    record.output_tokens = completion.output_tokens
    record.cost_usd = cost
    record.latency_ms = completion.latency_ms

    if not completion.text.strip():
        record.status = "empty_response"
        raise LLMError(f"{purpose}: model returned an empty response", model=model)

    return completion.text, record


__all__ = ["MAX_ATTEMPTS", "extract_json", "generate_structured", "generate_text"]
