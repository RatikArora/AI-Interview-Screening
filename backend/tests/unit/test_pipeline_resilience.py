"""A failing model call must degrade a run, not erase it.

Both pipelines fan out several agents concurrently and used to run them under a
TaskGroup: one section writer or competency assessor raising cancelled every
sibling, so a single bad call turned a run that already cost money into a run
with nothing to show for it. These tests monkeypatch the agent functions each
pipeline imports — no real model calls — and check what survives a failure and
what is still allowed to take the whole run down with it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from pydantic import BaseModel

from screening.core.errors import LLMError, PreparationError
from screening.llm import gateway
from screening.llm.base import CallRecord, Completion, CostBudget
from screening.llm.models import Tier
from screening.schemas.blueprint import Priority, Question, Section, SectionKind
from screening.schemas.common import Confidence, RoleFamily, SeniorityLevel
from screening.schemas.drafts import (
    DraftQuestion,
    InterviewPlan,
    InterviewVoice,
    PlannedSection,
    SectionQuestions,
)
from screening.schemas.findings import (
    CommunicationFinding,
    CompetencyFinding,
    DraftEvidence,
    GraphFinding,
    ReportNarrative,
)
from screening.schemas.profile import CandidateProfile, Competency, Experience, RoleSpec
from screening.schemas.report import DemonstrationLevel
from screening.schemas.transcript import Speaker, TranscriptTurn, TurnKind
from screening.services.analysis import pipeline as analysis_pipeline
from screening.services.analysis.pipeline import AnalysisInput, analyse_interview
from screening.services.preparation import pipeline as preparation_pipeline
from screening.services.preparation.pipeline import PreparationInput, prepare_interview
from tests.factories import make_blueprint


def _record(purpose: str) -> CallRecord:
    return CallRecord(
        purpose=purpose, provider="anthropic", model="test-model", prompt_version="v1"
    )


class _AgentBlewUpError(RuntimeError):
    """Stands in for whatever a real agent call can raise — schema errors,
    provider timeouts, the cost ceiling. The pipeline treats them all the same
    way: log and drop, not cancel-everything."""


# --- preparation -------------------------------------------------------------

PREP_PROFILE = CandidateProfile(
    full_name="Test Candidate",
    total_experience_years=6,
    inferred_seniority=SeniorityLevel.SENIOR,
    experiences=[Experience(organisation="Acme", title="Engineer", summary="Built billing.")],
)

PREP_ROLE = RoleSpec(
    title="Senior Backend Engineer",
    role_family=RoleFamily.ENGINEERING,
    target_seniority=SeniorityLevel.SENIOR,
    mission="Own backend services.",
    competencies=[
        Competency(id="system_design", name="System Design", description="Designs systems."),
        Competency(id="leadership", name="Leadership", description="Leads a team."),
        Competency(id="communication", name="Communication", description="Explains clearly."),
    ],
)


def _planned_section(
    title: str, competency_id: str, kind: SectionKind = SectionKind.COMPETENCY_PROBE
) -> PlannedSection:
    return PlannedSection(
        kind=kind,
        title=title,
        focus=f"Assess {competency_id}.",
        competency_ids=[competency_id],
        question_count=2,
    )


# Opens and closes the way a real plan must: the schema now enforces both ends.
PREP_PLAN = InterviewPlan(
    sections=[
        _planned_section("Warm-up", "communication", SectionKind.OPENING),
        _planned_section("Debugging", "system_design"),
        _planned_section("Leadership", "leadership"),
        _planned_section("Their questions", "communication", SectionKind.CANDIDATE_QUESTIONS),
    ]
)


def _draft_question() -> DraftQuestion:
    return DraftQuestion(
        text="Tell me about a time you debugged a hard production issue.",
        intent="Assess debugging depth.",
        competency_ids=["system_design"],
    )


def _prep_input() -> PreparationInput:
    return PreparationInput(
        interview_id="int_test",
        resume_text="A resume with enough content to extract a profile from.",
        job_description="A job description with enough content to extract a role from.",
        role_title="Senior Backend Engineer",
        total_minutes=30,
    )


async def _fake_extract_profile(
    resume_text: str, *, budget: CostBudget, notes: str | None = None
) -> tuple[CandidateProfile, CallRecord]:
    return PREP_PROFILE, _record("extract_profile")


async def _fake_extract_role(
    job_description: str, *, title: str, budget: CostBudget, notes: str | None = None
) -> tuple[RoleSpec, CallRecord]:
    return PREP_ROLE, _record("extract_role")


async def _fake_plan_interview(
    profile: CandidateProfile,
    role: RoleSpec,
    *,
    total_minutes: int,
    budget: CostBudget,
    notes: str | None = None,
) -> tuple[InterviewPlan, CallRecord]:
    return PREP_PLAN, _record("plan_interview")


def _make_write_section(
    *, fail_titles: set[str]
) -> Callable[..., Awaitable[tuple[SectionQuestions, CallRecord]]]:
    async def _write_section(
        section: PlannedSection,
        profile: CandidateProfile,
        role: RoleSpec,
        *,
        position: int,
        total_sections: int,
        budget: CostBudget,
        snippets: list[object] | None = None,
        notes: str | None = None,
    ) -> tuple[SectionQuestions, CallRecord]:
        if section.title in fail_titles:
            raise _AgentBlewUpError(f"{section.title} writer blew up")
        return (
            SectionQuestions(
                transition_in=f"Let's talk about {section.title.lower()}.",
                questions=[_draft_question()],
            ),
            _record("write_section"),
        )

    return _write_section


async def _fake_write_voice(
    profile: CandidateProfile,
    role: RoleSpec,
    *,
    total_minutes: int,
    first_section_focus: str,
    budget: CostBudget,
) -> tuple[InterviewVoice, CallRecord]:
    return (
        InterviewVoice(
            introduction="Hi, thanks for making the time today, I've read your background.",
            interviewer_persona="You are a warm, thorough interviewer who digs into specifics.",
            closing="That's everything from me — we'll follow up within a week.",
        ),
        _record("write_voice"),
    )


async def _failing_write_voice(
    profile: CandidateProfile,
    role: RoleSpec,
    *,
    total_minutes: int,
    first_section_focus: str,
    budget: CostBudget,
) -> tuple[InterviewVoice, CallRecord]:
    raise _AgentBlewUpError("voice writer blew up")


async def test_one_failed_section_writer_is_dropped_and_the_rest_survive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preparation_pipeline, "extract_profile", _fake_extract_profile)
    monkeypatch.setattr(preparation_pipeline, "extract_role", _fake_extract_role)
    monkeypatch.setattr(preparation_pipeline, "plan_interview", _fake_plan_interview)
    monkeypatch.setattr(
        preparation_pipeline, "write_section", _make_write_section(fail_titles={"Debugging"})
    )
    monkeypatch.setattr(preparation_pipeline, "write_voice", _fake_write_voice)

    result = await prepare_interview(_prep_input())

    assert result.dropped_sections == ["Debugging"]
    assert {s.title for s in result.blueprint.sections} == {
        "Warm-up",
        "Leadership",
        "Their questions",
    }


async def test_too_many_failed_section_writers_raises_preparation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preparation_pipeline, "extract_profile", _fake_extract_profile)
    monkeypatch.setattr(preparation_pipeline, "extract_role", _fake_extract_role)
    monkeypatch.setattr(preparation_pipeline, "plan_interview", _fake_plan_interview)
    monkeypatch.setattr(
        preparation_pipeline,
        "write_section",
        # Three of four, leaving one — below the floor a real interview needs.
        _make_write_section(fail_titles={"Debugging", "Leadership", "Their questions"}),
    )
    monkeypatch.setattr(preparation_pipeline, "write_voice", _fake_write_voice)

    with pytest.raises(PreparationError):
        await prepare_interview(_prep_input())


async def test_voice_writer_failure_is_still_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preparation_pipeline, "extract_profile", _fake_extract_profile)
    monkeypatch.setattr(preparation_pipeline, "extract_role", _fake_extract_role)
    monkeypatch.setattr(preparation_pipeline, "plan_interview", _fake_plan_interview)
    monkeypatch.setattr(
        preparation_pipeline, "write_section", _make_write_section(fail_titles=set())
    )
    monkeypatch.setattr(preparation_pipeline, "write_voice", _failing_write_voice)

    with pytest.raises(PreparationError):
        await prepare_interview(_prep_input())


# --- analysis -----------------------------------------------------------------

ANALYSIS_ROLE = RoleSpec(
    title="Engineering Manager",
    role_family=RoleFamily.ENGINEERING,
    target_seniority=SeniorityLevel.SENIOR,
    mission="Lead the platform team.",
    competencies=[
        Competency(id="system_design", name="System Design", description="Designs systems."),
        Competency(id="leadership", name="Leadership", description="Leads a team."),
    ],
)

SYSTEM_DESIGN_ANSWER = (
    "We split the monolith into a billing service because month-end invoicing was "
    "blocking every other deploy. I chose a dual-write cutover so we could roll "
    "back at any point without downtime, then decommissioned the old path once "
    "reconciliation had run clean for two full billing cycles."
)
LEADERSHIP_ANSWER = (
    "I inherited a team that had missed three deadlines in a row and morale was "
    "low. I sat down with each engineer individually, found the actual blocker was "
    "an untested deploy pipeline, and we spent a sprint fixing that before touching "
    "the roadmap again. Deadlines stopped slipping after that."
)

ANALYSIS_BLUEPRINT = make_blueprint(
    sections=[
        Section(
            id="sec_design",
            kind=SectionKind.COMPETENCY_PROBE,
            title="Design",
            transition_in="Let's talk about a system you designed.",
            priority=Priority.ESSENTIAL,
            questions=[
                Question(
                    id="q1",
                    text="Describe a system you designed end to end.",
                    intent="Assess design depth.",
                    competency_ids=["system_design"],
                    priority=Priority.ESSENTIAL,
                    target_seconds=150,
                )
            ],
        ),
        Section(
            id="sec_leadership",
            kind=SectionKind.BEHAVIOURAL,
            title="Leadership",
            transition_in="Now, tell me about leading a team through something hard.",
            priority=Priority.ESSENTIAL,
            questions=[
                Question(
                    id="q2",
                    text="Tell me about a time you led a team through a hard decision.",
                    intent="Assess leadership.",
                    competency_ids=["leadership"],
                    priority=Priority.ESSENTIAL,
                    target_seconds=150,
                )
            ],
        ),
    ]
)


def _analysis_turns() -> list[TranscriptTurn]:
    return [
        TranscriptTurn(
            id="turn_q1",
            speaker=Speaker.INTERVIEWER,
            kind=TurnKind.QUESTION,
            text="Describe a system you designed end to end.",
            start_ms=0,
            end_ms=5_000,
            question_id="q1",
        ),
        TranscriptTurn(
            id="turn_a1",
            speaker=Speaker.CANDIDATE,
            kind=TurnKind.ANSWER,
            text=SYSTEM_DESIGN_ANSWER,
            start_ms=5_000,
            end_ms=60_000,
            question_id="q1",
        ),
        TranscriptTurn(
            id="turn_q2",
            speaker=Speaker.INTERVIEWER,
            kind=TurnKind.QUESTION,
            text="Tell me about a time you led a team through a hard decision.",
            start_ms=60_000,
            end_ms=65_000,
            question_id="q2",
        ),
        TranscriptTurn(
            id="turn_a2",
            speaker=Speaker.CANDIDATE,
            kind=TurnKind.ANSWER,
            text=LEADERSHIP_ANSWER,
            start_ms=65_000,
            end_ms=120_000,
            question_id="q2",
        ),
    ]


def _analysis_input() -> AnalysisInput:
    return AnalysisInput(
        interview_id="int_test",
        candidate_name="Test Candidate",
        role_spec=ANALYSIS_ROLE,
        blueprint=ANALYSIS_BLUEPRINT,
        turns=_analysis_turns(),
        events=[],
        duration_seconds=600,
    )


def _make_assess_competency(
    *, fail_ids: set[str]
) -> Callable[..., Awaitable[tuple[CompetencyFinding, CallRecord]]]:
    async def _assess(
        competency: Competency,
        role: RoleSpec,
        blueprint: object,
        turns: list[TranscriptTurn],
        *,
        budget: CostBudget,
        tier: object = None,
    ) -> tuple[CompetencyFinding, CallRecord]:
        if competency.id in fail_ids:
            raise _AgentBlewUpError(f"{competency.id} assessor blew up")
        turn_id = "turn_a1" if competency.id == "system_design" else "turn_a2"
        quote = (SYSTEM_DESIGN_ANSWER if competency.id == "system_design" else LEADERSHIP_ANSWER)[
            :40
        ]
        return (
            CompetencyFinding(
                competency_id=competency.id,
                level=DemonstrationLevel.STRONG_EVIDENCE,
                confidence=Confidence.HIGH,
                summary=f"Demonstrated {competency.id} clearly.",
                evidence=[DraftEvidence(turn_id=turn_id, quote=quote)],
            ),
            _record("assess_competency"),
        )

    return _assess


async def _fake_profile_communication(
    role: RoleSpec, turns: list[TranscriptTurn], *, budget: CostBudget, tier: object = None
) -> tuple[CommunicationFinding, CallRecord]:
    return (
        CommunicationFinding(
            structure="Answers had a clear beginning, middle and end.",
            clarity="Explained decisions without unnecessary jargon.",
            concision="Stayed on the question asked.",
            evidence=[DraftEvidence(turn_id="turn_a1", quote=SYSTEM_DESIGN_ANSWER[:40])],
        ),
        _record("profile_communication"),
    )


async def _fake_build_graph(
    candidate_name: str, turns: list[TranscriptTurn], *, budget: CostBudget
) -> tuple[GraphFinding, CallRecord]:
    return GraphFinding(), _record("build_graph")


async def _failing_build_graph(
    candidate_name: str, turns: list[TranscriptTurn], *, budget: CostBudget
) -> tuple[GraphFinding, CallRecord]:
    raise _AgentBlewUpError("graph builder blew up")


async def _fake_write_narrative(
    *,
    candidate_name: str,
    role: RoleSpec,
    findings_summary: str,
    communication_summary: str,
    not_assessed: str,
    turns: list[TranscriptTurn],
    budget: CostBudget,
    deep: bool = False,
) -> tuple[ReportNarrative, CallRecord]:
    return (
        ReportNarrative(
            executive_summary="The candidate showed solid technical ownership in this interview."
        ),
        _record("write_narrative"),
    )


async def test_one_failed_competency_assessor_is_marked_not_assessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        analysis_pipeline, "assess_competency", _make_assess_competency(fail_ids={"leadership"})
    )
    monkeypatch.setattr(analysis_pipeline, "profile_communication", _fake_profile_communication)
    monkeypatch.setattr(analysis_pipeline, "build_graph", _fake_build_graph)
    monkeypatch.setattr(analysis_pipeline, "write_narrative", _fake_write_narrative)

    result = await analyse_interview(_analysis_input())

    by_id = {o.competency_id: o for o in result.report.competencies}
    assert by_id["leadership"].level is DemonstrationLevel.NOT_ASSESSED
    assert (
        by_id["leadership"].summary
        == "This competency could not be assessed because the analysis step failed."
    )
    assert by_id["system_design"].level is DemonstrationLevel.STRONG_EVIDENCE


async def test_failed_graph_builder_yields_an_empty_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        analysis_pipeline, "assess_competency", _make_assess_competency(fail_ids=set())
    )
    monkeypatch.setattr(analysis_pipeline, "profile_communication", _fake_profile_communication)
    monkeypatch.setattr(analysis_pipeline, "build_graph", _failing_build_graph)
    monkeypatch.setattr(analysis_pipeline, "write_narrative", _fake_write_narrative)

    result = await analyse_interview(_analysis_input())

    assert result.graph.nodes == []
    assert result.graph.edges == []
    assert result.report.executive_summary


# --- transient provider failures --------------------------------------------


class _FlakyProvider:
    """Fails the way a dropped connection does, then succeeds."""

    name = "flaky"

    def __init__(self, failures: int, payload: str) -> None:
        self.calls = 0
        self._failures = failures
        self._payload = payload

    async def complete(self, **_: object) -> Completion:
        self.calls += 1
        if self.calls <= self._failures:
            raise LLMError("anthropic call failed: Request timed out or interrupted.")
        return Completion(
            text=self._payload,
            model="test-model",
            input_tokens=10,
            output_tokens=10,
            latency_ms=5,
        )


class _Tiny(BaseModel):
    value: str


async def test_a_dropped_connection_is_retried_not_fatal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A preparation run used to die outright on a provider timeout, after
    paying for every other agent in it.
    """
    provider = _FlakyProvider(failures=2, payload='{"value": "ok"}')
    monkeypatch.setattr(gateway, "provider_for", lambda _model: provider)
    monkeypatch.setattr(gateway, "TRANSIENT_BACKOFF_SECONDS", 0.0)

    result, _record = await gateway.generate_structured(
        _Tiny,
        system="s",
        user="u",
        purpose="test",
        prompt_version="v1",
        budget=CostBudget(limit_usd=1.0, purpose="test"),
        tier=Tier.FAST,
    )

    assert result.value == "ok"
    assert provider.calls == 3


async def test_a_permanent_provider_failure_still_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bad key fails identically every time; retrying only wastes minutes."""
    provider = _FlakyProvider(failures=99, payload="")
    monkeypatch.setattr(gateway, "provider_for", lambda _model: provider)

    async def _bad_key(**_: object) -> Completion:
        provider.calls += 1
        raise LLMError("anthropic call failed: invalid x-api-key")

    monkeypatch.setattr(provider, "complete", _bad_key)

    with pytest.raises(LLMError):
        await gateway.generate_structured(
            _Tiny,
            system="s",
            user="u",
            purpose="test",
            prompt_version="v1",
            budget=CostBudget(limit_usd=1.0, purpose="test"),
            tier=Tier.FAST,
        )

    assert provider.calls == 1
