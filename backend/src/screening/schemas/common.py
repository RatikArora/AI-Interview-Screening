"""Shared primitives for every contract in the system."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# Bumped whenever a blueprint change is not backward compatible. Persisted on
# every generated artifact so old interviews stay readable after a schema change.
BLUEPRINT_SCHEMA_VERSION = "1.0"
REPORT_SCHEMA_VERSION = "1.0"


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    """Readable, sortable-enough identifiers. Prefixes make logs greppable."""
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


class StrictModel(BaseModel):
    """Base for all contracts: unknown fields are an error, not a shrug.

    Applies to LLM output too. If a model invents a field, we want a loud
    failure and a repair retry rather than silently dropped data.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=False,
        validate_assignment=True,
        str_strip_whitespace=True,
        use_enum_values=False,
    )


class RoleFamily(StrEnum):
    """Role families the platform can interview for.

    The engine is role-agnostic; this only selects rubric and prompt fragments.
    """

    ENGINEERING = "engineering"
    # Testing is not a junior kind of engineering, and interviewing for it as
    # though it were asks people what they built instead of what they caught.
    QUALITY = "quality"
    PRODUCT = "product"
    DESIGN = "design"
    SALES = "sales"
    CUSTOMER_SUCCESS = "customer_success"
    MARKETING = "marketing"
    HR = "hr"
    FINANCE = "finance"
    OPERATIONS = "operations"
    # Deliberately not a failure state. Anything without its own rubric lands
    # here and is interviewed from the job description's own responsibilities.
    OTHER = "other"


class SeniorityLevel(StrEnum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    STAFF = "staff"
    LEAD = "lead"
    MANAGER = "manager"
    DIRECTOR = "director"


class Confidence(StrEnum):
    """How much weight a downstream reader should give an inferred value."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class GenerationMetadata(StrictModel):
    """Provenance for anything a model produced.

    Ground rule 6: no generated artifact is stored without enough information
    to reproduce or explain it later.
    """

    model: str
    prompt_version: str
    generated_at: datetime = Field(default_factory=utc_now)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    attempts: int = 1


__all__ = [
    "BLUEPRINT_SCHEMA_VERSION",
    "REPORT_SCHEMA_VERSION",
    "Confidence",
    "GenerationMetadata",
    "RoleFamily",
    "SeniorityLevel",
    "StrictModel",
    "new_id",
    "utc_now",
]
