"""Model tiers.

Work is decomposed into narrow agents, and each agent picks a tier by the
*shape* of its task rather than by how important the task feels. A narrow job
with a small output validates on the first attempt far more often than a broad
one, which is why decomposition saves money even before model choice does.

    NANO       one-line classification, yes/no judgements
    FAST       structured extraction from a document; mechanical, verifiable
    WRITER     anything a human will hear or read verbatim
    ANALYST    multi-step reasoning over a full transcript
    REASONING  small-output decisions with outsized downstream leverage

REASONING is the expensive tier and is used in exactly two places: choosing
what the interview is about, and composing the final report. Both emit under a
couple of thousand tokens against a well-defined schema, so the strongest model
costs pennies while shaping everything downstream. Every call on this tier
passes a hard ``max_output_tokens`` ceiling — an expensive model with an
unbounded output is how preparation budgets disappear.

Overriding a tier is a configuration change, never a code change, so no agent
hardcodes a model id.
"""

from __future__ import annotations

from enum import StrEnum


class Tier(StrEnum):
    NANO = "nano"
    FAST = "fast"
    WRITER = "writer"
    ANALYST = "analyst"
    REASONING = "reasoning"


# Ceilings applied when a caller does not specify one. They exist to make an
# unbounded generation impossible rather than to be tuned per prompt.
DEFAULT_MAX_OUTPUT_TOKENS: dict[Tier, int] = {
    Tier.NANO: 256,
    Tier.FAST: 6_000,
    Tier.WRITER: 8_000,
    Tier.ANALYST: 12_000,
    Tier.REASONING: 4_000,
}


def resolve(tier: Tier) -> str:
    """Look up the configured model for a tier.

    Imported lazily so this module stays free of a settings import cycle.
    """
    from screening.core.config import settings

    return {
        Tier.NANO: settings.model_nano,
        Tier.FAST: settings.model_fast,
        Tier.WRITER: settings.model_writer,
        Tier.ANALYST: settings.model_analyst,
        Tier.REASONING: settings.model_reasoning,
    }[tier]


__all__ = ["DEFAULT_MAX_OUTPUT_TOKENS", "Tier", "resolve"]
