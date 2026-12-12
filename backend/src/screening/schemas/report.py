"""Recruiter report and the knowledge graph behind it.

Two principles are enforced here rather than merely documented:

1. **Evidence or it did not happen.** Every finding carries at least one
   transcript span with timestamps. A finding cannot be constructed without
   one, so an unsupported assertion from a model fails validation and never
   reaches a recruiter.

2. **The report does not decide.** There is no hire recommendation, no overall
   score, and no ranking. Competency observations describe what the candidate
   demonstrated; a human decides what that is worth. This is a deliberate
   product constraint and a legal one.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from screening.schemas.common import (
    REPORT_SCHEMA_VERSION,
    Confidence,
    GenerationMetadata,
    StrictModel,
    new_id,
)


class EvidenceSpan(StrictModel):
    """A verbatim, seekable citation from the interview."""

    turn_id: str
    question_id: str | None = None
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    quote: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _ordered(self) -> EvidenceSpan:
        if self.end_ms < self.start_ms:
            raise ValueError("end_ms cannot precede start_ms")
        return self


class DemonstrationLevel(StrEnum):
    """How strongly a competency showed up. Descriptive, never a score.

    NOT_ASSESSED matters as much as the others: when the time budgeter sheds a
    question, the competency it covered must read as unexamined rather than as
    a weakness the candidate displayed.
    """

    STRONG_EVIDENCE = "strong_evidence"
    SOME_EVIDENCE = "some_evidence"
    LIMITED_EVIDENCE = "limited_evidence"
    NOT_DEMONSTRATED = "not_demonstrated"
    NOT_ASSESSED = "not_assessed"


class CompetencyObservation(StrictModel):
    competency_id: str
    competency_name: str
    level: DemonstrationLevel
    confidence: Confidence
    summary: str = Field(max_length=1200)
    evidence: list[EvidenceSpan] = Field(default_factory=list)
    # Things a human interviewer should dig into in the next round.
    open_questions: list[str] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def _claims_require_evidence(self) -> CompetencyObservation:
        if self.level is not DemonstrationLevel.NOT_ASSESSED and not self.evidence:
            raise ValueError(
                f"competency '{self.competency_id}' asserts {self.level} without evidence"
            )
        if self.level is DemonstrationLevel.NOT_ASSESSED and self.evidence:
            raise ValueError("a competency marked not_assessed must not cite evidence")
        return self


class CommunicationProfile(StrictModel):
    """Observable communication characteristics, described not graded."""

    structure: str = Field(max_length=800, description="How they organise an explanation")
    clarity: str = Field(max_length=800)
    concision: str = Field(max_length=800)
    # Ratio of candidate to total words; a screening interview should be
    # candidate-dominated, so a low value usually indicts the interviewer.
    candidate_talk_ratio: float = Field(ge=0, le=1)
    handled_ambiguity: str | None = Field(default=None, max_length=800)
    evidence: list[EvidenceSpan] = Field(default_factory=list, min_length=1)


class IntegritySignalType(StrEnum):
    """Observable anomalies. Facts, not accusations.

    V1 deliberately does not attempt to prevent or prove cheating. It records
    what was observable and leaves interpretation to a human, because every
    automated inference here has a benign explanation as often as not.
    """

    LONG_PAUSE_BEFORE_ANSWER = "long_pause_before_answer"
    ABRUPT_REGISTER_SHIFT = "abrupt_register_shift"
    ANSWER_CONTRADICTS_RESUME = "answer_contradicts_resume"
    ANSWER_CONTRADICTS_EARLIER_ANSWER = "answer_contradicts_earlier_answer"
    REPEATED_DISCONNECTION = "repeated_disconnection"


class IntegritySignal(StrictModel):
    type: IntegritySignalType
    description: str = Field(max_length=800)
    at_ms: int = Field(ge=0)
    evidence: list[EvidenceSpan] = Field(default_factory=list)
    # Stated explicitly on every signal so it is impossible to read the field
    # as a verdict.
    benign_explanations: list[str] = Field(
        min_length=1,
        max_length=4,
        description="Ordinary reasons this could occur, shown alongside the signal",
    )


# --- knowledge graph -------------------------------------------------------


class NodeType(StrEnum):
    CANDIDATE = "candidate"
    SKILL = "skill"
    PROJECT = "project"
    ORGANISATION = "organisation"
    COMPETENCY = "competency"
    RESPONSE = "response"
    ARTEFACT = "artefact"


class EdgeType(StrEnum):
    DEMONSTRATED = "demonstrated"
    WORKED_ON = "worked_on"
    USED = "used"
    EMPLOYED_AT = "employed_at"
    OWNED = "owned"
    DECIDED = "decided"
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"


class GraphNode(StrictModel):
    """A node in the candidate knowledge graph.

    Stored in Postgres as normalised rows rather than a graph database: at one
    graph per interview, adjacency queries are trivial and Neo4j would buy
    nothing but another thing to operate.
    """

    id: str = Field(default_factory=lambda: new_id("node"))
    type: NodeType
    label: str = Field(max_length=300)
    properties: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class GraphEdge(StrictModel):
    id: str = Field(default_factory=lambda: new_id("edge"))
    type: EdgeType
    source_id: str
    target_id: str
    confidence: Confidence = Confidence.MEDIUM
    evidence: list[EvidenceSpan] = Field(default_factory=list)


class KnowledgeGraph(StrictModel):
    interview_id: str
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    generation: GenerationMetadata | None = None

    @model_validator(mode="after")
    def _edges_connect_real_nodes(self) -> KnowledgeGraph:
        known = {n.id for n in self.nodes}
        for edge in self.edges:
            if edge.source_id not in known or edge.target_id not in known:
                raise ValueError(f"edge {edge.id} references a node outside the graph")
        return self


# --- the report ------------------------------------------------------------


class InterviewHighlight(StrictModel):
    """A moment worth a recruiter's 30 seconds."""

    headline: str = Field(max_length=200)
    why_it_matters: str = Field(max_length=600)
    evidence: list[EvidenceSpan] = Field(min_length=1, max_length=3)


class CoverageNote(StrictModel):
    """What the interview did not get to, and why. Prevents silent gaps."""

    competency_id: str
    reason: str = Field(max_length=400)


class InterviewReport(StrictModel):
    schema_version: str = REPORT_SCHEMA_VERSION
    id: str = Field(default_factory=lambda: new_id("rep"))
    interview_id: str
    candidate_name: str
    role_title: str

    # Two or three sentences a recruiter reads before deciding to read more.
    executive_summary: str = Field(min_length=50, max_length=1500)
    highlights: list[InterviewHighlight] = Field(default_factory=list, max_length=6)
    competencies: list[CompetencyObservation] = Field(default_factory=list)
    communication: CommunicationProfile | None = None
    integrity_signals: list[IntegritySignal] = Field(default_factory=list)
    not_assessed: list[CoverageNote] = Field(default_factory=list)

    # Questions for the human interviewer in the next round — the most useful
    # output of the whole system, and the clearest statement that this is a
    # screening aid rather than a decision.
    recommended_probes: list[str] = Field(default_factory=list, max_length=8)

    interview_duration_seconds: int = Field(ge=0)
    generation: GenerationMetadata | None = None

    @model_validator(mode="after")
    def _no_hiring_verdict_leaks_in(self) -> InterviewReport:
        # Guards against a model helpfully volunteering a recommendation in the
        # summary, which would undermine the human-decides guarantee.
        banned = ("strong hire", "do not hire", "no hire", "reject", "recommend hiring")
        lowered = self.executive_summary.lower()
        found = [phrase for phrase in banned if phrase in lowered]
        if found:
            raise ValueError(f"executive_summary must not contain a hiring verdict: {found}")
        return self


__all__ = [
    "CommunicationProfile",
    "CompetencyObservation",
    "CoverageNote",
    "DemonstrationLevel",
    "EdgeType",
    "EvidenceSpan",
    "GraphEdge",
    "GraphNode",
    "IntegritySignal",
    "IntegritySignalType",
    "InterviewHighlight",
    "InterviewReport",
    "KnowledgeGraph",
    "NodeType",
]
