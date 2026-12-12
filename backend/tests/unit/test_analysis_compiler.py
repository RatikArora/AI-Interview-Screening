"""The half of analysis that must never be wrong.

Everything here decides what a recruiter is shown about a real person. A model
that invents a citation, or a competency that reads as a weakness when the
interview simply never asked about it, are the two failures with actual
consequences — so both are pinned down here rather than left to a prompt.
"""

from __future__ import annotations

from screening.schemas.common import Confidence, RoleFamily, SeniorityLevel
from screening.schemas.findings import (
    CommunicationFinding,
    CompetencyFinding,
    DraftEdge,
    DraftEvidence,
    DraftNode,
    GraphFinding,
)
from screening.schemas.profile import Competency, RoleSpec
from screening.schemas.report import DemonstrationLevel, EdgeType, NodeType
from screening.schemas.transcript import (
    EventType,
    InterviewEvent,
    Speaker,
    TranscriptTurn,
    TurnKind,
)
from screening.services.analysis.compiler import (
    compile_communication,
    compile_competency,
    compile_graph,
    resolve_evidence,
    strip_citations,
    talk_ratio,
    unasked_competency_ids,
)
from tests.factories import make_blueprint

ANSWER = (
    "We chose a dual-write cutover because a hard switch meant downtime we "
    "could not take during month-end billing."
)


def _turns() -> list[TranscriptTurn]:
    return [
        TranscriptTurn(
            id="turn_q1",
            speaker=Speaker.INTERVIEWER,
            kind=TurnKind.QUESTION,
            text="Walk me through how you approached that.",
            start_ms=0,
            end_ms=5_000,
            question_id="q1",
        ),
        TranscriptTurn(
            id="turn_a1",
            speaker=Speaker.CANDIDATE,
            kind=TurnKind.ANSWER,
            text=ANSWER,
            start_ms=5_000,
            end_ms=40_000,
            question_id="q1",
        ),
    ]


def _by_id(turns: list[TranscriptTurn]) -> dict[str, TranscriptTurn]:
    return {t.id: t for t in turns}


# --- evidence ---------------------------------------------------------------


def test_evidence_citing_a_real_turn_becomes_a_seekable_span() -> None:
    turns = _turns()
    spans = resolve_evidence(
        [DraftEvidence(turn_id="turn_a1", quote="We chose a dual-write cutover")], _by_id(turns)
    )

    assert len(spans) == 1
    assert spans[0].start_ms == 5_000
    assert spans[0].end_ms == 40_000
    # Carried through so the report can group findings by question.
    assert spans[0].question_id == "q1"


def test_evidence_citing_an_invented_turn_is_dropped() -> None:
    spans = resolve_evidence(
        [DraftEvidence(turn_id="turn_does_not_exist", quote="something plausible")],
        _by_id(_turns()),
    )
    assert spans == []


def test_quote_longer_than_the_turn_it_cites_is_dropped() -> None:
    """A quote that outgrows its turn was assembled, not quoted."""
    spans = resolve_evidence(
        [DraftEvidence(turn_id="turn_a1", quote=ANSWER + " And then I rewrote the scheduler.")],
        _by_id(_turns()),
    )
    assert spans == []


# --- competency findings ----------------------------------------------------


def test_claim_without_surviving_evidence_is_demoted_not_published() -> None:
    turns = _turns()
    observation = compile_competency(
        CompetencyFinding(
            competency_id="system_design",
            level=DemonstrationLevel.STRONG_EVIDENCE,
            confidence=Confidence.HIGH,
            summary="Explained the cutover clearly.",
            evidence=[DraftEvidence(turn_id="turn_hallucinated", quote="anything")],
        ),
        "System design",
        _by_id(turns),
    )

    assert observation.level is DemonstrationLevel.NOT_ASSESSED
    assert observation.evidence == []


def test_supported_claim_survives_intact() -> None:
    turns = _turns()
    observation = compile_competency(
        CompetencyFinding(
            competency_id="system_design",
            level=DemonstrationLevel.STRONG_EVIDENCE,
            confidence=Confidence.HIGH,
            summary="Explained the cutover and what it cost.",
            evidence=[DraftEvidence(turn_id="turn_a1", quote="We chose a dual-write cutover")],
            open_questions=["How did the two stores get reconciled?"],
        ),
        "System design",
        _by_id(turns),
    )

    assert observation.level is DemonstrationLevel.STRONG_EVIDENCE
    assert len(observation.evidence) == 1
    assert observation.open_questions == ["How did the two stores get reconciled?"]


# --- coverage ---------------------------------------------------------------


def _role(*competency_ids: str) -> RoleSpec:
    return RoleSpec(
        title="Senior Backend Engineer",
        role_family=RoleFamily.ENGINEERING,
        target_seniority=SeniorityLevel.SENIOR,
        mission="Own the services the rest of engineering builds on.",
        competencies=[
            Competency(id=cid, name=cid.replace("_", " ").title(), description="…")
            for cid in competency_ids
        ],
    )


def test_competency_is_unexamined_when_its_question_was_shed_for_time() -> None:
    shed = InterviewEvent(
        type=EventType.SECTION_SKIPPED_FOR_TIME, at_ms=1_000, detail={"question_id": "q1"}
    )

    unexamined = unasked_competency_ids(_role("system_design"), make_blueprint(), _turns(), [shed])
    assert "system_design" in unexamined


def test_competency_is_examined_only_when_the_candidate_actually_answered() -> None:
    role = _role("system_design")
    blueprint = make_blueprint()

    assert unasked_competency_ids(role, blueprint, _turns(), []) == set()
    # The question was asked but nothing came back: unexamined, not failed.
    interviewer_only = [t for t in _turns() if t.speaker is Speaker.INTERVIEWER]
    assert "system_design" in unasked_competency_ids(role, blueprint, interviewer_only, [])


def test_role_competency_with_no_question_at_all_is_unexamined() -> None:
    """The most unexamined case of all, and the one easiest to miss.

    Deriving the universe from the questions asked excluded exactly the
    competencies the interview never planned to cover, leaving them to be
    judged by a model against a transcript that never mentions them.
    """
    role = _role("system_design", "mentorship")

    assert unasked_competency_ids(role, make_blueprint(), _turns(), []) == {"mentorship"}


# --- communication ----------------------------------------------------------


def test_talk_ratio_is_computed_from_the_transcript() -> None:
    turns = _turns()
    interviewer_words = len(turns[0].text.split())
    candidate_words = len(turns[1].text.split())
    expected = candidate_words / (candidate_words + interviewer_words)

    assert talk_ratio(turns) == round(expected, 3)


def test_communication_profile_is_dropped_when_nothing_supports_it() -> None:
    turns = _turns()
    finding = CommunicationFinding(
        structure="Answers had a clear beginning and end.",
        clarity="Explained without jargon.",
        concision="Stayed on the question.",
        evidence=[DraftEvidence(turn_id="turn_invented", quote="anything")],
    )

    assert compile_communication(finding, turns, _by_id(turns)) is None


# --- prose ------------------------------------------------------------------


def test_turn_ids_are_stripped_out_of_prose() -> None:
    """Observed live: every prose field came back threaded with raw turn ids."""
    text = (
        "She owned the outage [872c1093-23f9-4760-b7d8-32472282a0b9] and named the "
        "monitoring gap [44b184d4-2a48-4315-88d4-df7c6ce2b79c; "
        "14724d09-6981-4ccf-97f9-fbca9b3c48db]."
    )

    assert strip_citations(text) == "She owned the outage and named the monitoring gap."


def test_a_visible_model_self_correction_is_stripped_too() -> None:
    text = (
        "Rollback was flipping reads back "
        "[db1bdc96-4a11-4779-bc01-33c3d0441441 — use db1bdc96-4a11-4779-bc01-33c3d0491441]."
    )

    assert strip_citations(text) == "Rollback was flipping reads back."


def test_prose_without_citations_is_left_alone() -> None:
    text = "She diagnosed the sequential scan, then added a summary table."

    assert strip_citations(text) == text


def test_stripping_reaches_the_compiled_observation() -> None:
    turns = _turns()
    observation = compile_competency(
        CompetencyFinding(
            competency_id="system_design",
            level=DemonstrationLevel.STRONG_EVIDENCE,
            confidence=Confidence.HIGH,
            summary="Explained the cutover [turn_a1] in detail.",
            evidence=[DraftEvidence(turn_id="turn_a1", quote="We chose a dual-write cutover")],
        ),
        "System design",
        _by_id(turns),
    )

    assert observation.summary == "Explained the cutover in detail."
    # The citation still exists — as a span the interface can link and seek to.
    assert observation.evidence[0].turn_id == "turn_a1"


# --- graph ------------------------------------------------------------------


def test_graph_edges_to_unknown_nodes_are_dropped() -> None:
    turns = _turns()
    finding = GraphFinding(
        nodes=[
            DraftNode(key="priya", type=NodeType.CANDIDATE, label="Priya Nair"),
            DraftNode(key="billing", type=NodeType.PROJECT, label="Billing migration"),
        ],
        edges=[
            DraftEdge(type=EdgeType.WORKED_ON, source_key="priya", target_key="billing"),
            DraftEdge(type=EdgeType.USED, source_key="priya", target_key="never_defined"),
        ],
    )

    graph = compile_graph(finding, "int_test", _by_id(turns))

    assert len(graph.nodes) == 2
    assert len(graph.edges) == 1
    # The surviving edge points at real node ids, which is what the contract
    # validates and what the foreign keys require on the way into Postgres.
    node_ids = {n.id for n in graph.nodes}
    assert graph.edges[0].source_id in node_ids
    assert graph.edges[0].target_id in node_ids
