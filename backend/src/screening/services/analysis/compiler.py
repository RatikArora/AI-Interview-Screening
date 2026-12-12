"""Turning model findings into a report that cannot cite something imaginary.

Every citation a model produces is checked against the transcript it was shown.
A span naming an unknown turn is dropped; a claim left with no surviving span
is demoted to "not assessed" rather than published unsupported. This is the
mechanical half of the promise the report schema makes — the schema refuses a
finding with no evidence, and this refuses evidence that does not exist.

Also here, and deliberately not asked of a model:

* the talk ratio, which is arithmetic over the transcript
* which competencies went unexamined, which is derivable from the blueprint and
  the event log

A model asked for either will sometimes be wrong, and both appear in a document
a recruiter relies on.
"""

from __future__ import annotations

import re

from screening.core.logging import get_logger
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.common import new_id
from screening.schemas.findings import (
    CommunicationFinding,
    CompetencyFinding,
    DraftEvidence,
    GraphFinding,
    ReportNarrative,
)
from screening.schemas.profile import RoleSpec
from screening.schemas.report import (
    CommunicationProfile,
    CompetencyObservation,
    CoverageNote,
    DemonstrationLevel,
    EvidenceSpan,
    GraphEdge,
    GraphNode,
    InterviewHighlight,
    InterviewReport,
    KnowledgeGraph,
)
from screening.schemas.transcript import EventType, InterviewEvent, Speaker, TranscriptTurn

logger = get_logger(__name__)

# A bracketed group containing a turn id: "[a4f9…]", "[a4f9…; b7c2…]", and the
# occasional visible self-correction "[a4f9… — use a4f9…]".
_INLINE_CITATION = re.compile(
    r"\s*\[[^\]]*(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|turn_[0-9a-z]{2,})[^\]]*\]"
)
_SPACE_BEFORE_PUNCTUATION = re.compile(r"\s+([.,;:!?])")


def strip_citations(text: str) -> str:
    """Remove turn ids a model wrote into prose.

    Told not to and told twice, models still thread citations through sentences,
    because in most contexts that is the helpful thing to do. Here the evidence
    already travels beside the prose as structured spans, so an id in the middle
    of a sentence is noise a recruiter has to read past. Enforced rather than
    requested: the prompt is a preference, this is the guarantee.
    """
    cleaned = _INLINE_CITATION.sub("", text)
    cleaned = _SPACE_BEFORE_PUNCTUATION.sub(r"\1", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def resolve_evidence(
    claims: list[DraftEvidence], turns_by_id: dict[str, TranscriptTurn]
) -> list[EvidenceSpan]:
    """Keep only citations pointing at turns that actually exist.

    The quote is taken as written rather than re-derived from the turn: models
    legitimately cite a phrase from within a long answer, and the turn's
    timestamps still make it seekable. What is verified is that the turn is real
    and that the quote is not longer than the turn it claims to come from.
    """
    spans: list[EvidenceSpan] = []
    for claim in claims:
        turn = turns_by_id.get(claim.turn_id)
        if turn is None:
            logger.warning("evidence_cites_unknown_turn", turn_id=claim.turn_id)
            continue
        if len(claim.quote) > len(turn.text) + 1:
            logger.warning("evidence_quote_longer_than_turn", turn_id=claim.turn_id)
            continue
        spans.append(
            EvidenceSpan(
                turn_id=turn.id,
                question_id=turn.question_id,
                start_ms=turn.start_ms,
                end_ms=turn.end_ms,
                quote=claim.quote,
            )
        )
    return spans


def unasked_competency_ids(
    role: RoleSpec,
    blueprint: InterviewBlueprint,
    turns: list[TranscriptTurn],
    events: list[InterviewEvent],
) -> set[str]:
    """Competencies no answered question covered.

    A competency whose only question was shed for time, or asked but never
    answered, is unexamined. Reporting it as a weakness would penalise a
    candidate for the interview's own scheduling.

    The universe is the role's competencies, not the blueprint's. A competency
    the interview never even planned to cover is the most unexamined of all, and
    deriving the universe from the questions asked silently excluded exactly
    those — leaving them to be judged by a model against a transcript that never
    mentions them.
    """
    shed = {
        str(event.detail.get("question_id"))
        for event in events
        if event.type is EventType.SECTION_SKIPPED_FOR_TIME
    }
    answered = {
        turn.question_id
        for turn in turns
        if turn.speaker is Speaker.CANDIDATE and turn.question_id is not None
    }

    covered: set[str] = set()
    for section in blueprint.sections:
        for question in section.questions:
            if question.id in shed or question.id not in answered:
                continue
            covered.update(question.competency_ids)

    return {competency.id for competency in role.competencies} - covered


def compile_competency(
    finding: CompetencyFinding,
    name: str,
    turns_by_id: dict[str, TranscriptTurn],
    *,
    force_not_assessed: bool = False,
) -> CompetencyObservation:
    """One finding, with its unsupportable claims stripped out."""
    evidence = [] if force_not_assessed else resolve_evidence(finding.evidence, turns_by_id)
    level = finding.level

    if force_not_assessed:
        level = DemonstrationLevel.NOT_ASSESSED
    elif level is not DemonstrationLevel.NOT_ASSESSED and not evidence:
        # The model asserted something and then could not point at it. That is
        # exactly the failure the report exists to prevent.
        logger.warning(
            "competency_claim_without_valid_evidence",
            competency_id=finding.competency_id,
            claimed_level=level.value,
        )
        level = DemonstrationLevel.NOT_ASSESSED
    elif level is DemonstrationLevel.NOT_ASSESSED:
        evidence = []

    summary = (
        finding.summary
        if level is not DemonstrationLevel.NOT_ASSESSED
        else (finding.summary or "This competency was not examined in the interview.")
    )
    return CompetencyObservation(
        competency_id=finding.competency_id,
        competency_name=name,
        level=level,
        confidence=finding.confidence,
        summary=strip_citations(summary)[:1200],
        evidence=evidence,
        open_questions=[strip_citations(q) for q in finding.open_questions],
    )


def compile_communication(
    finding: CommunicationFinding,
    turns: list[TranscriptTurn],
    turns_by_id: dict[str, TranscriptTurn],
) -> CommunicationProfile | None:
    """None when nothing it said can be supported; the field is optional for that."""
    evidence = resolve_evidence(finding.evidence, turns_by_id)
    if not evidence:
        logger.warning("communication_profile_dropped_no_evidence")
        return None
    return CommunicationProfile(
        structure=strip_citations(finding.structure),
        clarity=strip_citations(finding.clarity),
        concision=strip_citations(finding.concision),
        candidate_talk_ratio=talk_ratio(turns),
        handled_ambiguity=(
            strip_citations(finding.handled_ambiguity) if finding.handled_ambiguity else None
        ),
        evidence=evidence,
    )


def talk_ratio(turns: list[TranscriptTurn]) -> float:
    candidate = sum(t.word_count for t in turns if t.speaker is Speaker.CANDIDATE)
    interviewer = sum(t.word_count for t in turns if t.speaker is Speaker.INTERVIEWER)
    total = candidate + interviewer
    return round(candidate / total, 3) if total else 0.0


def compile_graph(
    finding: GraphFinding, interview_id: str, turns_by_id: dict[str, TranscriptTurn]
) -> KnowledgeGraph:
    """Assign durable node ids and drop edges that do not connect two real nodes."""
    ids_by_key = {node.key: new_id("node") for node in finding.nodes}
    nodes = [
        GraphNode(
            id=ids_by_key[node.key], type=node.type, label=node.label, properties=node.properties
        )
        for node in finding.nodes
    ]

    edges: list[GraphEdge] = []
    for edge in finding.edges:
        source = ids_by_key.get(edge.source_key)
        target = ids_by_key.get(edge.target_key)
        if source is None or target is None:
            logger.warning("graph_edge_references_unknown_node", type=edge.type.value)
            continue
        edges.append(
            GraphEdge(
                type=edge.type,
                source_id=source,
                target_id=target,
                confidence=edge.confidence,
                evidence=resolve_evidence(edge.evidence, turns_by_id),
            )
        )
    return KnowledgeGraph(interview_id=interview_id, nodes=nodes, edges=edges)


def compile_report(
    *,
    interview_id: str,
    candidate_name: str,
    role: RoleSpec,
    narrative: ReportNarrative,
    competencies: list[CompetencyObservation],
    communication: CommunicationProfile | None,
    turns_by_id: dict[str, TranscriptTurn],
    duration_seconds: int,
) -> InterviewReport:
    highlights = [
        InterviewHighlight(
            headline=strip_citations(h.headline),
            why_it_matters=strip_citations(h.why_it_matters),
            evidence=spans,
        )
        for h in narrative.highlights
        # A highlight is a claim about a moment; without the moment it is just
        # an assertion, and the contract requires at least one span anyway.
        if (spans := resolve_evidence(h.evidence, turns_by_id))
    ]
    not_assessed = [
        CoverageNote(
            competency_id=observation.competency_id,
            reason="No answered question in this interview covered it.",
        )
        for observation in competencies
        if observation.level is DemonstrationLevel.NOT_ASSESSED
    ]
    return InterviewReport(
        interview_id=interview_id,
        candidate_name=candidate_name,
        role_title=role.title,
        executive_summary=strip_citations(narrative.executive_summary),
        highlights=highlights,
        competencies=competencies,
        communication=communication,
        not_assessed=not_assessed,
        recommended_probes=[strip_citations(p) for p in narrative.recommended_probes],
        interview_duration_seconds=duration_seconds,
    )


__all__ = [
    "compile_communication",
    "compile_competency",
    "compile_graph",
    "compile_report",
    "resolve_evidence",
    "talk_ratio",
    "unasked_competency_ids",
]
