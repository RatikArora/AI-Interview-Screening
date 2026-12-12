"""The analysis agents.

Same shape as the preparation agents — one job, one tier, one small validated
output — with the tiers moved up. Nothing here is latency-sensitive, and the
output is read by a person making a decision about someone's career, so the
cheapest defensible model is the wrong economy.

    assess_competency     ANALYST    reasoning over a full transcript, one per competency
    profile_communication ANALYST    same transcript, different lens
    build_graph           ANALYST    entity extraction with citations
    write_narrative       REASONING  small output, sets the tone of the whole report
"""

from __future__ import annotations

from screening.llm.base import CallRecord, CostBudget
from screening.llm.gateway import generate_structured
from screening.llm.models import Tier
from screening.llm.prompts.analysis import (
    COMMUNICATION_PROMPT_VERSION,
    COMMUNICATION_SYSTEM,
    COMPETENCY_PROMPT_VERSION,
    COMPETENCY_SYSTEM,
    GRAPH_PROMPT_VERSION,
    GRAPH_SYSTEM,
    NARRATIVE_PROMPT_VERSION,
    NARRATIVE_SYSTEM,
    VERIFY_PROMPT_VERSION,
    VERIFY_SYSTEM,
    communication_user_prompt,
    competency_user_prompt,
    graph_user_prompt,
    narrative_user_prompt,
    verify_user_prompt,
)
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.findings import (
    CommunicationFinding,
    CompetencyFinding,
    GraphFinding,
    ReportNarrative,
)
from screening.schemas.profile import Competency, RoleSpec
from screening.schemas.transcript import TranscriptTurn

# Low across the board. This stage reports what happened; creative variation in
# a hiring document is a defect, and two runs over one transcript should not
# disagree about what a candidate said.
ANALYSIS_TEMPERATURE = 0.2


async def assess_competency(
    competency: Competency,
    role: RoleSpec,
    blueprint: InterviewBlueprint,
    turns: list[TranscriptTurn],
    *,
    budget: CostBudget,
    tier: Tier = Tier.ANALYST,
) -> tuple[CompetencyFinding, CallRecord]:
    """Judge one competency. Safe to run concurrently with its peers.

    ``tier`` is overridable so the deep re-analysis can run the same assessment
    on the reasoning model; the standard pass keeps ANALYST.
    """
    return await generate_structured(
        CompetencyFinding,
        system=COMPETENCY_SYSTEM,
        user=competency_user_prompt(competency, role, blueprint, turns),
        purpose="assess_competency",
        prompt_version=COMPETENCY_PROMPT_VERSION,
        budget=budget,
        tier=tier,
        max_output_tokens=4_000,
        temperature=ANALYSIS_TEMPERATURE,
    )


async def verify_competency(
    finding: CompetencyFinding,
    competency: Competency,
    turns: list[TranscriptTurn],
    *,
    budget: CostBudget,
    tier: Tier = Tier.REASONING,
) -> tuple[CompetencyFinding, CallRecord]:
    """Adversarially re-check one assessment against the transcript.

    The deep pass's second opinion: a fresh reader tries to break the first
    reader's conclusion — is every cited quote real, and does it actually carry
    the weight the level claims? An assessment that survives is returned
    unchanged; one that doesn't comes back with a lower level or confidence and
    the reason folded into its summary. It never invents new evidence, and it
    never revises a fair NOT_ASSESSED into a finding.
    """
    return await generate_structured(
        CompetencyFinding,
        system=VERIFY_SYSTEM,
        user=verify_user_prompt(finding, competency, turns),
        purpose="verify_competency",
        prompt_version=VERIFY_PROMPT_VERSION,
        budget=budget,
        tier=tier,
        max_output_tokens=4_000,
        temperature=ANALYSIS_TEMPERATURE,
    )


async def profile_communication(
    role: RoleSpec,
    turns: list[TranscriptTurn],
    *,
    budget: CostBudget,
    tier: Tier = Tier.ANALYST,
) -> tuple[CommunicationFinding, CallRecord]:
    return await generate_structured(
        CommunicationFinding,
        system=COMMUNICATION_SYSTEM,
        user=communication_user_prompt(role, turns),
        purpose="profile_communication",
        prompt_version=COMMUNICATION_PROMPT_VERSION,
        budget=budget,
        tier=tier,
        max_output_tokens=3_000,
        temperature=ANALYSIS_TEMPERATURE,
    )


async def build_graph(
    candidate_name: str, turns: list[TranscriptTurn], *, budget: CostBudget
) -> tuple[GraphFinding, CallRecord]:
    return await generate_structured(
        GraphFinding,
        system=GRAPH_SYSTEM,
        user=graph_user_prompt(candidate_name, turns),
        purpose="build_graph",
        prompt_version=GRAPH_PROMPT_VERSION,
        budget=budget,
        tier=Tier.ANALYST,
        max_output_tokens=8_000,
        temperature=ANALYSIS_TEMPERATURE,
    )


async def write_narrative(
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
    """The summary, highlights and next-round probes.

    On REASONING for the same reason the interview architect is: the output is
    barely a thousand tokens, and it is the part of the report a recruiter is
    most likely to act on directly.

    ``deep`` turns on the coverage-critic instruction: the probes must reckon
    explicitly with the competencies the interview never reached and say how a
    next round would actually establish each one.
    """
    return await generate_structured(
        ReportNarrative,
        system=NARRATIVE_SYSTEM,
        user=narrative_user_prompt(
            candidate_name=candidate_name,
            role=role,
            findings_summary=findings_summary,
            communication_summary=communication_summary,
            not_assessed=not_assessed,
            turns=turns,
            deep=deep,
        ),
        purpose="write_narrative",
        prompt_version=NARRATIVE_PROMPT_VERSION,
        budget=budget,
        tier=Tier.REASONING,
        max_output_tokens=4_000,
        temperature=ANALYSIS_TEMPERATURE,
    )


__all__ = [
    "assess_competency",
    "build_graph",
    "profile_communication",
    "verify_competency",
    "write_narrative",
]
