"""What a live interview actually costs.

The numbers below are one real 12-minute interview, taken from the session usage
the SDK reported at the end of it. They are here because the console spent weeks
quoting $0.88 for an interview that cost $2.19: preparation and analysis were on
the ledger and the conversation itself was not.
"""

from __future__ import annotations

from screening.llm.pricing import (
    PRICES,
    RealtimeUsage,
    estimate_cost_usd,
    estimate_realtime_cost_usd,
    price_for,
)

# Interview 07d0b36b, 12 minutes, 82 turns.
MEASURED = RealtimeUsage(
    model="gpt-realtime",
    input_audio_tokens=109_129,
    input_cached_audio_tokens=86_464,
    input_text_tokens=208_929,
    input_cached_text_tokens=187_200,
    output_audio_tokens=5_587,
    output_text_tokens=2_128,
)


def test_a_real_interview_prices_between_one_and_two_dollars() -> None:
    cost = estimate_realtime_cost_usd(MEASURED)
    assert 1.20 < cost < 1.45, cost


def test_the_cache_discount_is_what_keeps_it_affordable() -> None:
    """Priced without it the same call is 3.5x more, and over any sane budget."""
    price = PRICES["gpt-realtime"]
    undiscounted = (
        MEASURED.input_audio_tokens * (price.audio_input_per_mtok or 0)
        + MEASURED.input_text_tokens * price.input_per_mtok
        + MEASURED.output_audio_tokens * (price.audio_output_per_mtok or 0)
        + MEASURED.output_text_tokens * price.output_per_mtok
    ) / 1_000_000
    assert undiscounted > 4.50
    assert estimate_realtime_cost_usd(MEASURED) < undiscounted / 3


def test_audio_costs_more_than_the_same_count_of_text_tokens() -> None:
    """The dimension the ledger ignored entirely: 8x on input, 4x on output."""
    audio = RealtimeUsage(
        model="gpt-realtime", input_audio_tokens=10_000, output_audio_tokens=1_000
    )
    text = RealtimeUsage(model="gpt-realtime", input_text_tokens=10_000, output_text_tokens=1_000)
    assert estimate_realtime_cost_usd(audio) > estimate_realtime_cost_usd(text)


def test_the_plain_text_estimate_cannot_price_a_live_call() -> None:
    """It misses both the audio premium and the cache discount, which do not
    cancel — feeding these totals through it lands eight cents out."""
    as_text = estimate_cost_usd("gpt-realtime", MEASURED.input_tokens, MEASURED.output_tokens)
    assert abs(as_text - estimate_realtime_cost_usd(MEASURED)) > 0.05


def test_totals_reconcile_with_their_parts() -> None:
    assert MEASURED.input_tokens == 318_058
    assert MEASURED.output_tokens == 7_715


def test_an_unpriced_model_costs_nothing_rather_than_crashing() -> None:
    assert estimate_realtime_cost_usd(RealtimeUsage(model="some-model-we-never-added")) == 0.0


def test_the_realtime_model_we_run_resolves_to_realtime_prices() -> None:
    """`gpt-realtime` must not fall through to a mini entry, or to nothing."""
    price = price_for("gpt-realtime")
    assert price is not None
    assert price.audio_output_per_mtok == 64.00


def test_cached_tokens_larger_than_the_total_never_produce_a_negative_bill() -> None:
    odd = RealtimeUsage(
        model="gpt-realtime", input_audio_tokens=10, input_cached_audio_tokens=99_999
    )
    assert estimate_realtime_cost_usd(odd) >= 0.0
