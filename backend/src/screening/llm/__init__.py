"""Model gateway.

Nothing outside this package may import a provider SDK directly. Centralising
calls is what makes retries, cost ceilings, schema validation and the spend
ledger uniform instead of per-caller folklore.
"""

from screening.llm.base import CallRecord, Completion, CostBudget
from screening.llm.gateway import generate_structured, generate_text

__all__ = [
    "CallRecord",
    "Completion",
    "CostBudget",
    "generate_structured",
    "generate_text",
]
