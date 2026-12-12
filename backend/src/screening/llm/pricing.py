"""Token pricing used for cost ceilings and the spend ledger.

These figures are estimates and MUST be reconciled against the providers'
current pricing pages before this runs on real budgets. They exist so the
gateway can refuse to overspend, not so finance can bill from them.

An unknown model costs 0 by this table, which would silently disable the
ceiling — so the gateway logs a warning whenever it prices one, rather than
failing closed on a model someone legitimately added.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """US dollars per one million tokens."""

    input_per_mtok: float
    output_per_mtok: float
    # Realtime models bill audio separately and far more expensively than text.
    audio_input_per_mtok: float | None = None
    audio_output_per_mtok: float | None = None
    # Cached input, which decides whether a live interview is affordable. A
    # realtime session re-sends the whole conversation every turn, so 86% of one
    # measured 12-minute interview's 318k input tokens were cache hits. At the
    # full rate that call prices at $4.72; at the cached rate, $1.31. Confirm
    # this figure against the pricing page before anyone budgets on it.
    cached_input_per_mtok: float | None = None


# Prefix match, longest first, so dated snapshots inherit their family's price.
#
# Anthropic rates reconciled against the published model pricing on 2026-08-15.
# Four were wrong, and not harmlessly: opus-5 was carrying Opus-3-era $15/$75,
# which tripled the single most expensive call in the pipeline — the narrative
# writer — and so tripled its share of every report's displayed cost.
PRICES: dict[str, ModelPrice] = {
    # --- Anthropic ---
    "claude-opus-5": ModelPrice(5.00, 25.00),
    # $5/$25 from Opus 4.5 onward; only 4.0 and 4.1 are the older $15/$75, which
    # is what the bare "claude-opus-4" prefix below now means.
    "claude-opus-4-5": ModelPrice(5.00, 25.00),
    "claude-opus-4-6": ModelPrice(5.00, 25.00),
    "claude-opus-4-7": ModelPrice(5.00, 25.00),
    "claude-opus-4-8": ModelPrice(5.00, 25.00),
    "claude-opus-4": ModelPrice(15.00, 75.00),
    # Sonnet 5 lists at $3/$15; an introductory $2/$10 runs to 2026-08-31. The
    # list rate is kept deliberately — a ceiling that under-estimates is the one
    # failure mode this table must not have.
    "claude-sonnet-5": ModelPrice(3.00, 15.00),
    "claude-sonnet-4": ModelPrice(3.00, 15.00),
    "claude-haiku-4": ModelPrice(1.00, 5.00),
    # Above Opus, not equal to Sonnet — this was carrying Sonnet's rate, which
    # under-counted it more than threefold.
    "claude-fable-5": ModelPrice(10.00, 50.00),
    # --- OpenAI text ---
    "gpt-5.5-pro": ModelPrice(15.00, 120.00),
    "gpt-5.5": ModelPrice(1.75, 14.00),
    "gpt-5.4-nano": ModelPrice(0.05, 0.40),
    "gpt-5.4-mini": ModelPrice(0.25, 2.00),
    "gpt-5.4": ModelPrice(1.25, 10.00),
    "gpt-5": ModelPrice(1.25, 10.00),
    "gpt-4o-mini": ModelPrice(0.15, 0.60),
    "gpt-4o": ModelPrice(2.50, 10.00),
    # --- OpenAI realtime (audio dominates the bill) ---
    "gpt-realtime-2.1-mini": ModelPrice(
        0.60,
        2.40,
        audio_input_per_mtok=10.00,
        audio_output_per_mtok=20.00,
        cached_input_per_mtok=0.30,
    ),
    "gpt-realtime-mini": ModelPrice(
        0.60,
        2.40,
        audio_input_per_mtok=10.00,
        audio_output_per_mtok=20.00,
        cached_input_per_mtok=0.30,
    ),
    "gpt-realtime": ModelPrice(
        4.00,
        16.00,
        audio_input_per_mtok=32.00,
        audio_output_per_mtok=64.00,
        cached_input_per_mtok=0.40,
    ),
}


@dataclass(frozen=True, slots=True)
class RealtimeUsage:
    """One live interview's token counts, split the way realtime bills them.

    Audio and text are priced an order of magnitude apart, and most of the input
    is a cache hit, so a single input/output pair cannot price this at all.
    """

    model: str
    input_audio_tokens: int = 0
    input_cached_audio_tokens: int = 0
    input_text_tokens: int = 0
    input_cached_text_tokens: int = 0
    output_audio_tokens: int = 0
    output_text_tokens: int = 0

    @property
    def input_tokens(self) -> int:
        return self.input_audio_tokens + self.input_text_tokens

    @property
    def output_tokens(self) -> int:
        return self.output_audio_tokens + self.output_text_tokens


def price_for(model: str) -> ModelPrice | None:
    """Longest-prefix lookup, so 'gpt-5.5-2026-04-23' resolves to 'gpt-5.5'."""
    for prefix in sorted(PRICES, key=len, reverse=True):
        if model.startswith(prefix):
            return PRICES[prefix]
    return None


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price = price_for(model)
    if price is None:
        return 0.0
    return (input_tokens * price.input_per_mtok + output_tokens * price.output_per_mtok) / 1_000_000


def estimate_realtime_cost_usd(usage: RealtimeUsage) -> float:
    """Price a live interview: audio and text, cached and fresh, separately.

    Any dimension the table does not carry falls back to the text rate, so a
    model added without audio prices is under-counted rather than free.
    """
    price = price_for(usage.model)
    if price is None:
        return 0.0
    audio_in = price.audio_input_per_mtok or price.input_per_mtok
    audio_out = price.audio_output_per_mtok or price.output_per_mtok
    cached_in = price.cached_input_per_mtok or price.input_per_mtok
    # Reported cached counts are a subset of the totals, so the fresh half is the
    # difference. Clamped because a provider that ever reports them the other way
    # round should cost us nothing, not a negative bill.
    fresh_audio = max(usage.input_audio_tokens - usage.input_cached_audio_tokens, 0)
    fresh_text = max(usage.input_text_tokens - usage.input_cached_text_tokens, 0)
    return (
        fresh_audio * audio_in
        + fresh_text * price.input_per_mtok
        + (usage.input_cached_audio_tokens + usage.input_cached_text_tokens) * cached_in
        + usage.output_audio_tokens * audio_out
        + usage.output_text_tokens * price.output_per_mtok
    ) / 1_000_000


__all__ = [
    "PRICES",
    "ModelPrice",
    "RealtimeUsage",
    "estimate_cost_usd",
    "estimate_realtime_cost_usd",
    "price_for",
]
