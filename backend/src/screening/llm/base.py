"""Provider-agnostic types for model invocation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from screening.core.errors import CostCeilingExceededError


@dataclass(frozen=True, slots=True)
class Completion:
    """A single provider response, normalised across vendors."""

    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    stop_reason: str | None = None


@runtime_checkable
class Provider(Protocol):
    """Minimal surface every provider adapter implements."""

    name: str

    async def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        max_output_tokens: int,
        temperature: float,
    ) -> Completion: ...


@dataclass
class CostBudget:
    """A spend ceiling shared across every call in one job.

    Preparation and analysis each get one. Because it is checked before each
    call and debited after, a runaway retry loop stops costing money at the
    limit instead of at the invoice.
    """

    limit_usd: float
    purpose: str
    spent_usd: float = 0.0
    calls: int = 0
    max_calls: int = 25
    # Every record the gateway opened against this budget, successful or not.
    # A job that fails has still spent money, and the ledger has to show it —
    # returning records only on the success path meant a failed preparation run
    # was billed and never recorded.
    records: list[CallRecord] = field(default_factory=list)

    def check(self) -> None:
        if self.spent_usd >= self.limit_usd:
            raise CostCeilingExceededError(
                f"{self.purpose} reached its ${self.limit_usd:.2f} ceiling",
                spent_usd=round(self.spent_usd, 4),
            )
        if self.calls >= self.max_calls:
            raise CostCeilingExceededError(
                f"{self.purpose} exceeded {self.max_calls} model calls",
                calls=self.calls,
            )

    def charge(self, amount_usd: float) -> None:
        self.spent_usd += amount_usd
        self.calls += 1

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.limit_usd - self.spent_usd)


@dataclass
class CallRecord:
    """What the gateway hands back for the LLMCall ledger row."""

    purpose: str
    provider: str
    model: str
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    attempts: int = 1
    status: str = "ok"
    error: str | None = None
    repairs: list[str] = field(default_factory=list)


__all__ = ["CallRecord", "Completion", "CostBudget", "Provider"]
