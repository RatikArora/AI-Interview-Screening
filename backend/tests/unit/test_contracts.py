"""The contracts must refuse to represent invalid states.

Most of these guarantees exist because the data is produced by a language
model. A schema that merely describes the happy path would let a plausible-
sounding fabrication straight into a hiring decision.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from screening.schemas.blueprint import (
    ExpectedSignal,
    FollowUp,
    FollowUpTrigger,
    Question,
    Section,
    SectionKind,
    TriggerKind,
)
from screening.schemas.common import Confidence
from screening.schemas.drafts import FOCUS_MAX_CHARS, DraftQuestion, PlannedSection
from screening.schemas.profile import EXCERPT_MAX_CHARS, SourceRef
from screening.schemas.report import (
    CompetencyObservation,
    DemonstrationLevel,
    EdgeType,
    EvidenceSpan,
    GraphEdge,
    GraphNode,
    InterviewReport,
    KnowledgeGraph,
    NodeType,
)
from tests.factories import make_blueprint, make_question


class TestBlueprintIntegrity:
    def test_planned_content_may_not_exceed_the_slot(self) -> None:
        long_section = Section(
            id="sec_long",
            kind=SectionKind.COMPETENCY_PROBE,
            title="Too much",
            transition_in="Let's dig in.",
            questions=[make_question(qid=f"q{i}", target_seconds=300) for i in range(6)],
        )
        with pytest.raises(ValidationError, match="exceeds"):
            make_blueprint(sections=[long_section], total_minutes=15)

    def test_duplicate_question_ids_are_rejected(self) -> None:
        section = Section(
            id="sec_dupe",
            kind=SectionKind.COMPETENCY_PROBE,
            title="Duplicates",
            transition_in="Let's dig in.",
            questions=[make_question(qid="same"), make_question(qid="same")],
        )
        with pytest.raises(ValidationError, match="unique"):
            make_blueprint(sections=[section])

    def test_follow_up_cannot_reference_an_unknown_signal(self) -> None:
        with pytest.raises(ValidationError, match="unknown signal"):
            Question(
                id="q1",
                text="How did you approach the migration?",
                intent="probe ownership",
                expected_signals=[
                    ExpectedSignal(
                        id="rollback", description="rollback plan", keywords=["rollback"]
                    )
                ],
                follow_ups=[
                    FollowUp(
                        id="fu1",
                        text="What about testing?",
                        trigger=FollowUpTrigger(
                            kind=TriggerKind.MISSING_SIGNAL, signal_id="testing"
                        ),
                    )
                ],
            )

    def test_trigger_parameters_are_required_by_kind(self) -> None:
        with pytest.raises(ValidationError, match="requires min_words"):
            FollowUpTrigger(kind=TriggerKind.TOO_SHORT)


class TestEvidenceIsMandatory:
    def _span(self) -> EvidenceSpan:
        return EvidenceSpan(
            turn_id="turn_1",
            question_id="q1",
            start_ms=120_000,
            end_ms=148_000,
            quote="I wrote the rollback path first and we rehearsed it twice in staging.",
        )

    def test_a_claim_without_evidence_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="without evidence"):
            CompetencyObservation(
                competency_id="system_design",
                competency_name="System design",
                level=DemonstrationLevel.STRONG_EVIDENCE,
                confidence=Confidence.HIGH,
                summary="Designed a safe cutover.",
                evidence=[],
            )

    def test_a_claim_with_evidence_is_accepted(self) -> None:
        observation = CompetencyObservation(
            competency_id="system_design",
            competency_name="System design",
            level=DemonstrationLevel.STRONG_EVIDENCE,
            confidence=Confidence.HIGH,
            summary="Designed a safe cutover.",
            evidence=[self._span()],
        )
        assert observation.evidence[0].start_ms == 120_000

    def test_unassessed_competencies_must_not_cite_evidence(self) -> None:
        with pytest.raises(ValidationError, match="not_assessed"):
            CompetencyObservation(
                competency_id="mentoring",
                competency_name="Mentoring",
                level=DemonstrationLevel.NOT_ASSESSED,
                confidence=Confidence.LOW,
                summary="Not covered; the question was shed for time.",
                evidence=[self._span()],
            )


class TestReportNeverDecides:
    @pytest.mark.parametrize(
        "summary",
        [
            "Priya is a strong hire for this position and should move forward quickly.",
            "Given the gaps observed, do not hire for this role at this level.",
            "I recommend hiring this candidate based on the depth demonstrated here.",
        ],
    )
    def test_hiring_verdicts_are_rejected(self, summary: str) -> None:
        with pytest.raises(ValidationError, match="hiring verdict"):
            InterviewReport(
                interview_id="int_1",
                candidate_name="Priya Nair",
                role_title="Senior Backend Engineer",
                executive_summary=summary,
                interview_duration_seconds=1500,
            )

    def test_a_descriptive_summary_is_accepted(self) -> None:
        report = InterviewReport(
            interview_id="int_1",
            candidate_name="Priya Nair",
            role_title="Senior Backend Engineer",
            executive_summary=(
                "Priya described a billing migration in concrete detail, including the "
                "rollback rehearsal and the reasoning behind a dual-write cutover. Depth "
                "on cost trade-offs was not explored within the time available."
            ),
            interview_duration_seconds=1500,
        )
        assert report.schema_version == "1.0"


class TestKnowledgeGraph:
    def test_edges_must_connect_nodes_in_the_graph(self) -> None:
        node = GraphNode(id="node_a", type=NodeType.SKILL, label="PostgreSQL")
        with pytest.raises(ValidationError, match="outside the graph"):
            KnowledgeGraph(
                interview_id="int_1",
                nodes=[node],
                edges=[GraphEdge(type=EdgeType.USED, source_id="node_a", target_id="node_missing")],
            )


class TestOverlongFreeTextIsTrimmedNotRejected:
    """Both of these were observed failing a real preparation run.

    The model quoted more than the cap allowed and did it again on every
    retry, so one long string threw away an entire résumé parse. A cap that
    can end an interview is worse than a truncated quote.
    """

    def test_a_long_excerpt_is_truncated(self) -> None:
        ref = SourceRef(document="resume", excerpt="x" * 900)

        assert len(ref.excerpt) == EXCERPT_MAX_CHARS
        assert ref.excerpt.endswith("…")

    def test_a_short_excerpt_is_untouched(self) -> None:
        assert SourceRef(document="resume", excerpt="Led the billing migration.").excerpt == (
            "Led the billing migration."
        )

    def test_a_long_section_focus_is_truncated(self) -> None:
        section = PlannedSection(
            kind=SectionKind.EXPERIENCE_DEEP_DIVE,
            title="Experience",
            focus="y" * 900,
            competency_ids=["backend"],
            question_count=2,
        )

        assert len(section.focus) == FOCUS_MAX_CHARS
        assert section.focus.endswith("…")


class TestOneQuestionAtATime:
    """A candidate abandoned a real interview over this, saying twice that the
    interviewer was asking too many questions. The prompt says one thing per
    question; this makes the blatant case impossible to ship.
    """

    def test_a_stacked_question_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="one thing per question"):
            DraftQuestion(
                text="Which parts did you build? And where did you spend your time?",
                intent="probe ownership",
            )

    def test_a_single_question_is_accepted(self) -> None:
        question = DraftQuestion(
            text="Which parts of that pipeline did you build yourself?",
            intent="probe ownership",
        )

        assert question.text.count("?") == 1
