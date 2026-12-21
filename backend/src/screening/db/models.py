"""Persistence model.

Two decisions worth stating explicitly:

**Validated blobs, not shredded columns.** Blueprints, profiles and reports are
stored as JSONB rather than exploded into dozens of tables. They are always read
whole, they are versioned Pydantic contracts, and shredding them would mean a
migration every time a prompt learns to emit a new field. Anything queried
across interviews — competencies, graph edges, costs — *is* relational.

**The knowledge graph lives in Postgres.** Nodes and edges are ordinary rows.
One graph per interview means every traversal is a single indexed join, so Neo4j
would add an operational dependency and buy nothing.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from screening.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

# ---------------------------------------------------------------------------
# People and inputs
# ---------------------------------------------------------------------------


class Recruiter(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A recruiter, authenticated by Google Workspace SSO."""

    __tablename__ = "recruiters"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    google_subject: Mapped[str | None] = mapped_column(String(128), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Role(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A job description plus its parsed competency structure.

    Reusable, and that is the point. Every interview used to mint its own row
    from a freshly pasted description, so the same opening existed a dozen
    times over and a recruiter re-pasted the same text for every candidate.
    A role in the registry is written once and picked from a list.
    """

    __tablename__ = "roles"

    title: Mapped[str] = mapped_column(String(300))
    family: Mapped[str] = mapped_column(String(50), index=True)
    seniority: Mapped[str] = mapped_column(String(50))
    description_text: Mapped[str] = mapped_column(Text)
    description_storage_key: Mapped[str | None] = mapped_column(String(500))
    # Serialised schemas.profile.RoleSpec; null until preparation parses it.
    # Once parsed it is reused by every later interview for this role.
    role_spec: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_by_id: Mapped[str] = mapped_column(ForeignKey("recruiters.id", ondelete="RESTRICT"))

    # "manual" or the name of the system it came from, e.g. "otavo".
    source: Mapped[str] = mapped_column(String(30), default="manual", server_default="manual")
    # The posting id in that system, so a re-import updates rather than duplicates.
    external_id: Mapped[str | None] = mapped_column(String(120), unique=True, index=True)
    department: Mapped[str | None] = mapped_column(String(120))
    location: Mapped[str | None] = mapped_column(String(200))
    # Closed roles stay for the interviews that reference them, and drop out of
    # the picker. Deleting them would orphan history.
    is_open: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Set when a role is created ad hoc by an interview rather than deliberately
    # added to the registry, so the picker is not filled with one-offs.
    in_registry: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    created_by: Mapped[Recruiter] = relationship()


class Candidate(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A person being screened.

    Candidates are external, so everything here is personal data under DPDP and
    GDPR. ``purge_after`` drives scheduled deletion; nothing is kept indefinitely.
    """

    __tablename__ = "candidates"

    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(320), index=True)
    resume_storage_key: Mapped[str | None] = mapped_column(String(500))
    resume_text: Mapped[str | None] = mapped_column(Text)
    github_url: Mapped[str | None] = mapped_column(String(500))
    portfolio_url: Mapped[str | None] = mapped_column(String(500))
    # Serialised schemas.profile.CandidateProfile.
    profile: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


# ---------------------------------------------------------------------------
# Interviews
# ---------------------------------------------------------------------------


class Interview(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "interviews"
    __table_args__ = (
        Index("ix_interviews_status_created", "status", "created_at"),
        CheckConstraint(
            "scheduled_minutes BETWEEN 10 AND 45", name="scheduled_minutes_within_bounds"
        ),
    )

    candidate_id: Mapped[str] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), index=True
    )
    role_id: Mapped[str] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"), index=True)
    created_by_id: Mapped[str] = mapped_column(ForeignKey("recruiters.id", ondelete="RESTRICT"))

    # See services.interview.status.InterviewStatus for the allowed values and
    # the transitions between them.
    status: Mapped[str] = mapped_column(String(40), default="draft", index=True)
    scheduled_minutes: Mapped[int] = mapped_column(Integer, default=25)
    recruiter_notes: Mapped[str | None] = mapped_column(Text)
    # Structured shaping controls (schemas.interview_brief). Nullable because
    # they postdate the table and because "unset" is a real state — an interview
    # created before these existed, or by a caller that sent neither, is the
    # plain STANDARD interview.
    difficulty: Mapped[str | None] = mapped_column(String(20))
    focus_areas: Mapped[list[str] | None] = mapped_column(JSONB)

    # --- preparation ---
    # Serialised schemas.blueprint.InterviewBlueprint.
    blueprint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    blueprint_schema_version: Mapped[str | None] = mapped_column(String(16))
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    preparation_error: Mapped[str | None] = mapped_column(Text)

    # --- candidate access ---
    # Only the hash is stored: a database leak must not yield working invite
    # links, and the plaintext token exists solely inside the emailed URL.
    invite_token_hash: Mapped[str | None] = mapped_column(String(128), unique=True, index=True)
    invite_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invite_consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- consent (legally required before any recording) ---
    consent_granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_text_version: Mapped[str | None] = mapped_column(String(32))
    consent_ip_hash: Mapped[str | None] = mapped_column(String(128))

    # --- live session ---
    livekit_room: Mapped[str | None] = mapped_column(String(200), unique=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(String(40))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    audio_storage_key: Mapped[str | None] = mapped_column(String(500))

    # --- analysis ---
    # Written whenever the analysis job fails. Without it a failed run left the
    # interview sitting at COMPLETED forever, which the console could only
    # render as "analysing" — indistinguishable from a job still in flight, and
    # with nothing to tell anyone what went wrong or anything to retry.
    analysis_error: Mapped[str | None] = mapped_column(Text)
    analysis_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    candidate: Mapped[Candidate] = relationship()
    role: Mapped[Role] = relationship()
    created_by: Mapped[Recruiter] = relationship()
    events: Mapped[list[InterviewEventRow]] = relationship(
        back_populates="interview", cascade="all, delete-orphan"
    )
    turns: Mapped[list[TranscriptTurnRow]] = relationship(
        back_populates="interview", cascade="all, delete-orphan"
    )


class InterviewEventRow(Base, UUIDPrimaryKeyMixin):
    """Append-only log of what happened during an interview.

    This is the audit trail that makes an interview's conduct explainable: which
    questions were asked, what was shed for time, when the connection dropped.
    """

    __tablename__ = "interview_events"
    __table_args__ = (Index("ix_interview_events_interview_at", "interview_id", "at_ms"),)

    interview_id: Mapped[str] = mapped_column(ForeignKey("interviews.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(60), index=True)
    at_ms: Mapped[int] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    section_id: Mapped[str | None] = mapped_column(String(64))
    question_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    interview: Mapped[Interview] = relationship(back_populates="events")


class TranscriptTurnRow(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "transcript_turns"
    __table_args__ = (
        Index("ix_transcript_turns_interview_start", "interview_id", "start_ms"),
        CheckConstraint("end_ms >= start_ms", name="turn_bounds_ordered"),
    )

    interview_id: Mapped[str] = mapped_column(ForeignKey("interviews.id", ondelete="CASCADE"))
    speaker: Mapped[str] = mapped_column(String(20), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(Text)
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    section_id: Mapped[str | None] = mapped_column(String(64))
    question_id: Mapped[str | None] = mapped_column(String(64), index=True)
    follow_up_id: Mapped[str | None] = mapped_column(String(64))
    confidence: Mapped[float | None] = mapped_column(Float)
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False)

    interview: Mapped[Interview] = relationship(back_populates="turns")


# ---------------------------------------------------------------------------
# Post-interview intelligence
# ---------------------------------------------------------------------------


class Report(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "reports"
    # One report per (interview, kind): the standard pass and a deep re-analysis
    # coexist rather than one overwriting the other. Re-running a given kind
    # replaces its own row (see services.interviews.loader.persist), never the
    # other's.
    __table_args__ = (
        UniqueConstraint("interview_id", "kind", name="one_report_per_interview_kind"),
    )

    interview_id: Mapped[str] = mapped_column(
        ForeignKey("interviews.id", ondelete="CASCADE"), index=True
    )
    # "standard" (the fast automatic pass) or "deep" (the orchestrated re-run).
    kind: Mapped[str] = mapped_column(String(20), default="standard")
    schema_version: Mapped[str] = mapped_column(String(16))
    # Serialised schemas.report.InterviewReport.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(32))
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)

    interview: Mapped[Interview] = relationship()


class CompetencyResult(Base, UUIDPrimaryKeyMixin):
    """Flattened competency observations.

    Duplicated out of the report JSONB because these are the rows analytics
    actually query: how a competency is distributed across candidates, and
    whether the interview is systematically failing to assess something.
    """

    __tablename__ = "competency_results"
    __table_args__ = (
        UniqueConstraint("interview_id", "competency_id", name="one_result_per_competency"),
        Index("ix_competency_results_lookup", "competency_id", "level"),
    )

    interview_id: Mapped[str] = mapped_column(
        ForeignKey("interviews.id", ondelete="CASCADE"), index=True
    )
    competency_id: Mapped[str] = mapped_column(String(64))
    competency_name: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(30))
    confidence: Mapped[str] = mapped_column(String(10))
    summary: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)


class GraphNodeRow(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "graph_nodes"
    __table_args__ = (Index("ix_graph_nodes_interview_type", "interview_id", "type"),)

    interview_id: Mapped[str] = mapped_column(ForeignKey("interviews.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(40))
    label: Mapped[str] = mapped_column(String(300))
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class GraphEdgeRow(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "graph_edges"
    __table_args__ = (
        Index("ix_graph_edges_interview_source", "interview_id", "source_id"),
        Index("ix_graph_edges_interview_target", "interview_id", "target_id"),
    )

    interview_id: Mapped[str] = mapped_column(ForeignKey("interviews.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[str] = mapped_column(ForeignKey("graph_nodes.id", ondelete="CASCADE"))
    target_id: Mapped[str] = mapped_column(ForeignKey("graph_nodes.id", ondelete="CASCADE"))
    confidence: Mapped[str] = mapped_column(String(10), default="medium")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


class LLMCall(Base, UUIDPrimaryKeyMixin):
    """One row per model invocation.

    Every call is recorded whether it succeeded or not. This is simultaneously
    the cost ledger, the debugging trail, and the record of exactly which prompt
    version produced a given artefact.
    """

    __tablename__ = "llm_calls"
    __table_args__ = (Index("ix_llm_calls_interview_purpose", "interview_id", "purpose"),)

    interview_id: Mapped[str | None] = mapped_column(
        ForeignKey("interviews.id", ondelete="SET NULL"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(60), index=True)
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(32))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="ok")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Issue(Base, UUIDPrimaryKeyMixin):
    """One row per thing that went wrong, from the backend, the agent or a browser.

    Append-only and deliberately small: the Operations page groups rows by kind
    and message, so a failure that repeats shows once with a count rather than
    burying everything else.
    """

    __tablename__ = "issues"
    __table_args__ = (
        Index("ix_issues_kind_created", "kind", "created_at"),
        CheckConstraint("severity IN ('error', 'warning')", name="ck_issues_severity"),
        CheckConstraint("source IN ('backend', 'agent', 'browser')", name="ck_issues_source"),
    )

    kind: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(Text)
    interview_id: Mapped[str | None] = mapped_column(
        ForeignKey("interviews.id", ondelete="SET NULL"), index=True
    )
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AuditLog(Base, UUIDPrimaryKeyMixin):
    """Who did what to which candidate's data.

    Required for a hiring tool: if a decision is ever challenged, the questions
    asked, the report produced, and everyone who viewed it must be reconstructable.
    """

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_entity", "entity_type", "entity_id"),)

    actor_id: Mapped[str | None] = mapped_column(String(64), index=True)
    actor_email: Mapped[str | None] = mapped_column(String(320))
    action: Mapped[str] = mapped_column(String(60), index=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class IdempotencyRecord(Base, TimestampMixin):
    """Guards expensive, non-repeatable work.

    A retried Celery task must not bill a second preparation run. Tasks claim a
    key before doing anything costly and store the result against it.
    """

    __tablename__ = "idempotency_records"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="in_progress")
    result_ref: Mapped[str | None] = mapped_column(String(200))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


__all__ = [
    "AuditLog",
    "Candidate",
    "CompetencyResult",
    "GraphEdgeRow",
    "GraphNodeRow",
    "IdempotencyRecord",
    "Interview",
    "InterviewEventRow",
    "Issue",
    "LLMCall",
    "Recruiter",
    "Report",
    "Role",
    "TranscriptTurnRow",
]
