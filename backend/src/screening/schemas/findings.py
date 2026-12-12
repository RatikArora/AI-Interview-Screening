"""What the model is asked to produce during post-interview analysis.

The same split as ``drafts`` applies here, for the same reason: the model
judges, and code assembles. It reads the transcript and says what a competency
was demonstrated at and which turns show it; it does not mint identifiers,
compute the talk ratio, or decide which competencies went unasked. Those are
facts derivable from the event log, and a model asked to derive them will
occasionally derive them wrong in a document a recruiter then relies on.

Evidence here is a *claim* about a turn. ``services.analysis.compiler`` checks
every claimed turn id against the real transcript before it becomes an
``EvidenceSpan``, so a hallucinated citation cannot reach a report.
"""

from __future__ import annotations

from pydantic import Field

from screening.schemas.common import Confidence, StrictModel
from screening.schemas.report import DemonstrationLevel, EdgeType, NodeType


class DraftEvidence(StrictModel):
    """A citation the model believes supports its claim."""

    turn_id: str = Field(description="Exact turn id from the supplied transcript")
    quote: str = Field(min_length=1, max_length=2000, description="Verbatim words from that turn")


class CompetencyFinding(StrictModel):
    """One competency, judged against the whole interview."""

    competency_id: str
    level: DemonstrationLevel
    confidence: Confidence
    summary: str = Field(max_length=1200)
    evidence: list[DraftEvidence] = Field(default_factory=list, max_length=6)
    open_questions: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="What a human interviewer should dig into next round",
    )


class CommunicationFinding(StrictModel):
    """Described, never graded. The talk ratio is computed, not asked for."""

    structure: str = Field(max_length=800)
    clarity: str = Field(max_length=800)
    concision: str = Field(max_length=800)
    handled_ambiguity: str | None = Field(default=None, max_length=800)
    evidence: list[DraftEvidence] = Field(default_factory=list, max_length=6)


class DraftNode(StrictModel):
    # A key local to this response. The compiler assigns the durable id, so the
    # model never has to keep two identifier schemes straight.
    key: str = Field(max_length=64)
    type: NodeType
    label: str = Field(max_length=300)
    properties: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class DraftEdge(StrictModel):
    type: EdgeType
    source_key: str = Field(max_length=64)
    target_key: str = Field(max_length=64)
    confidence: Confidence = Confidence.MEDIUM
    evidence: list[DraftEvidence] = Field(default_factory=list, max_length=3)


class GraphFinding(StrictModel):
    """What the candidate said they did, as entities and relationships."""

    nodes: list[DraftNode] = Field(default_factory=list, max_length=60)
    edges: list[DraftEdge] = Field(default_factory=list, max_length=80)


class DraftHighlight(StrictModel):
    headline: str = Field(max_length=200)
    why_it_matters: str = Field(max_length=600)
    evidence: list[DraftEvidence] = Field(min_length=1, max_length=3)


class ReportNarrative(StrictModel):
    """The prose a recruiter reads first, written once the findings are in.

    Deliberately has no field for a recommendation. The contract rejects a
    hiring verdict in the summary; not offering the model a place to put one is
    the cheaper half of the same guarantee.
    """

    executive_summary: str = Field(min_length=50, max_length=1500)
    highlights: list[DraftHighlight] = Field(default_factory=list, max_length=6)
    recommended_probes: list[str] = Field(default_factory=list, max_length=8)


__all__ = [
    "CommunicationFinding",
    "CompetencyFinding",
    "DraftEdge",
    "DraftEvidence",
    "DraftHighlight",
    "DraftNode",
    "GraphFinding",
    "ReportNarrative",
]
