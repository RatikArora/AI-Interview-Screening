"""Application error taxonomy.

Every failure the system raises deliberately is an AppError carrying a stable
machine-readable ``code``. The API layer maps these to HTTP responses in one
place, so no route ever hand-rolls an error body and no internal detail leaks
into a candidate-facing response.
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class for all deliberate failures."""

    code: str = "internal_error"
    http_status: int = 500
    # Whether the message is safe to show to an external (candidate) caller.
    public: bool = False

    def __init__(self, message: str, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.context = context

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.context:
            body["detail"] = self.context
        return body


# --- client errors ---------------------------------------------------------


class ValidationError(AppError):
    code = "validation_error"
    http_status = 422
    public = True


class NotFoundError(AppError):
    code = "not_found"
    http_status = 404
    public = True


class ConflictError(AppError):
    """The request is valid but the resource is in an incompatible state."""

    code = "conflict"
    http_status = 409
    public = True


class AuthenticationError(AppError):
    code = "unauthenticated"
    http_status = 401
    public = True


class AuthorizationError(AppError):
    code = "forbidden"
    http_status = 403
    public = True


class RateLimitError(AppError):
    code = "rate_limited"
    http_status = 429
    public = True


# --- interview lifecycle ---------------------------------------------------


class InviteError(AppError):
    """A candidate interview link is invalid, expired, or already consumed."""

    code = "invalid_invite"
    http_status = 403
    public = True


class InterviewStateError(AppError):
    """An operation was attempted that the interview's current state forbids."""

    code = "invalid_interview_state"
    http_status = 409
    public = True


class ConsentRequiredError(AppError):
    """Recording cannot begin until the candidate has consented."""

    code = "consent_required"
    http_status = 403
    public = True


# --- AI / infrastructure ---------------------------------------------------


class LLMError(AppError):
    """A model call failed after exhausting retries."""

    code = "llm_error"
    http_status = 502


class LLMSchemaError(LLMError):
    """A model returned output that could not be coerced into its contract."""

    code = "llm_schema_error"


class CostCeilingExceededError(AppError):
    """A job would exceed its configured spend limit; refuse rather than bill."""

    code = "cost_ceiling_exceeded"
    http_status = 402


class PreparationError(AppError):
    """The interview blueprint could not be produced."""

    code = "preparation_failed"
    http_status = 500


class AnalysisError(AppError):
    """The recruiter report could not be produced from the interview."""

    code = "analysis_failed"
    http_status = 500


class RealtimeError(AppError):
    """The live voice session could not start or could not continue."""

    code = "realtime_failure"
    http_status = 503
    public = False


class InterviewerUnavailableError(RealtimeError):
    """The interviewer could not be started; safe to show the candidate."""

    public = True


class StorageError(AppError):
    code = "storage_error"
    http_status = 502


__all__ = [
    "AnalysisError",
    "AppError",
    "AuthenticationError",
    "AuthorizationError",
    "ConflictError",
    "ConsentRequiredError",
    "CostCeilingExceededError",
    "InterviewStateError",
    "InviteError",
    "LLMError",
    "LLMSchemaError",
    "NotFoundError",
    "PreparationError",
    "RateLimitError",
    "RealtimeError",
    "StorageError",
    "ValidationError",
]
