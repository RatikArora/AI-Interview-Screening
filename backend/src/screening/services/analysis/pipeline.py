"""The post-interview intelligence pipeline.

Runs once the candidate has hung up, so nothing here is latency-sensitive. That
is the whole point of the two-phase design: the live interview stayed fast
because this exists.

    competency (xN) ─┐
    communication  ──┼──> narrative ──> compile ──> report + graph
    graph          ──┘

One wave of independent readers, then a single small writer that sees what they
found. The competency assessors dominate the wall time and all run at once, so
a twelve-competency role takes about as long as a four-competency one.

Competencies the interview never got to are never sent to a model at all. They
are known from the blueprint and the event log, and a model asked to judge a
competency on an empty transcript will find something to say about it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from screening.core.config import settings
from screening.core.errors import AnalysisError
from screening.core.logging import get_logger
from screening.llm.base import CallRecord, CostBudget
from screening.llm.models import Tier
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.common import Confidence, GenerationMetadata
from screening.schemas.findings import CompetencyFinding
from screening.schemas.profile import Competency, RoleSpec
from screening.schemas.report import (
    CompetencyObservation,
    DemonstrationLevel,
    InterviewReport,
    KnowledgeGraph,
)
from screening.schemas.transcript import InterviewEvent, Speaker, TranscriptTurn
from screening.services.analysis.agents import (
    assess_competency,
    build_graph,
    profile_communication,
    verify_competency,
    write_narrative,
)
from screening.services.analysis.compiler import (
    compile_communication,
    compile_competency,
    compile_graph,
    compile_report,
    unasked_competency_ids,
)

logger = get_logger(__name__)

# Below this nothing was said at all: a consent decline, an immediate drop-out,
# a session that never started.
#
# It was 50, which refused to report on a real interview where the candidate
# spoke 44 words — leaving the recruiter with no report, no reason, and a
# console stuck on "analysing". A thin interview is a finding in itself, and
# the assessors already have "not_demonstrated" and "not_assessed" to say so.
# Only a genuinely empty transcript is worth refusing.
MIN_CANDIDATE_WORDS = 10


@dataclass(slots=True)
class AnalysisInput:
    interview_id: str
    candidate_name: str
    role_spec: RoleSpec
    blueprint: InterviewBlueprint
    turns: list[TranscriptTurn]
    events: list[InterviewEvent]
    duration_seconds: int


@dataclass(slots=True)
class AnalysisResult:
    report: InterviewReport
    graph: KnowledgeGraph
    call_records: list[CallRecord] = field(default_factory=list)
    total_cost_usd: float = 0.0


def _findings_summary(observations: list[CompetencyObservation]) -> str:
    return "\n".join(
        f"- {o.competency_name} [{o.level.value}, confidence {o.confidence.value}]: {o.summary}"
        for o in observations
    )


async def _verify_all(
    assessed: list[tuple[Competency, CompetencyFinding | None]],
    turns: list[TranscriptTurn],
    *,
    budget: CostBudget,
    interview_id: str,
) -> list[tuple[Competency, CompetencyFinding | None]]:
    """Second-opinion every real finding, concurrently. Never lose one to a failure.

    A finding whose verification errors keeps its first-pass value rather than
    vanishing, and a synthetic NOT_ASSESSED is not sent to the verifier at all —
    there is nothing there to break.
    """

    async def one(
        competency: Competency, finding: CompetencyFinding | None
    ) -> tuple[Competency, CompetencyFinding | None]:
        if finding is None or finding.level is DemonstrationLevel.NOT_ASSESSED:
            return (competency, finding)
        try:
            verified, _ = await verify_competency(finding, competency, turns, budget=budget)
        except Exception as exc:
            logger.warning(
                "verify_failed",
                interview_id=interview_id,
                competency_id=competency.id,
                error_type=type(exc).__name__,
            )
            return (competency, finding)
        # The verifier returns a whole finding; pin the id back to the competency
        # it was asked about so a hallucinated id can never mislabel the row.
        return (competency, verified.model_copy(update={"competency_id": competency.id}))

    return list(await asyncio.gather(*(one(c, f) for c, f in assessed)))


async def analyse_interview(
    request: AnalysisInput, *, budget: CostBudget | None = None, deep: bool = False
) -> AnalysisResult:
    """Produce a recruiter report and knowledge graph from a conducted interview.

    ``deep`` is the re-analysis pass: the competency and communication readers
    run on the reasoning model, every real competency finding is adversarially
    re-checked, and the next-round probes must reckon with what was never
    covered. It produces the same report shape as the standard pass — richer
    content, not a different contract — so the same view renders both.
    """
    budget = budget or CostBudget(
        limit_usd=settings.max_deep_analysis_cost_usd if deep else settings.max_analysis_cost_usd,
        purpose="deep_analysis" if deep else "analysis",
        # Standard: one call per competency plus communication, graph, narrative.
        # Deep doubles the competency calls (assess + verify), so it needs more.
        max_calls=64 if deep else 40,
    )
    assess_tier = Tier.REASONING if deep else Tier.ANALYST

    spoken = sum(t.word_count for t in request.turns if t.speaker is Speaker.CANDIDATE)
    if spoken < MIN_CANDIDATE_WORDS:
        raise AnalysisError(
            f"the candidate spoke {spoken} words; there is nothing to analyse",
            interview_id=request.interview_id,
        )

    turns_by_id = {turn.id: turn for turn in request.turns}
    unexamined = unasked_competency_ids(
        request.role_spec, request.blueprint, request.turns, request.events
    )
    examined = [c for c in request.role_spec.competencies if c.id not in unexamined]

    logger.info(
        "analysis_started",
        interview_id=request.interview_id,
        turns=len(request.turns),
        competencies=len(examined),
        skipped_competencies=len(unexamined),
    )

    # Wave 1 — every reader at once. gather() rather than a TaskGroup: a report
    # missing one competency is still worth a recruiter's time, and cancelling
    # every sibling reader over one bad assessor would throw away output this
    # run already paid for. The communication and graph readers are their own
    # tasks, started before the gather so they run concurrently rather than
    # after the competency assessors finish.
    communication_task = asyncio.create_task(
        profile_communication(request.role_spec, request.turns, budget=budget, tier=assess_tier)
    )
    graph_task = asyncio.create_task(
        build_graph(request.candidate_name, request.turns, budget=budget)
    )
    competency_outcomes: list[
        tuple[CompetencyFinding, CallRecord] | BaseException
    ] = await asyncio.gather(
        *(
            assess_competency(
                competency,
                request.role_spec,
                request.blueprint,
                request.turns,
                budget=budget,
                tier=assess_tier,
            )
            for competency in examined
        ),
        return_exceptions=True,
    )

    names = {c.id: c.name for c in request.role_spec.competencies}
    # First-pass findings, paired with their competency; None marks an assessor
    # that raised. Kept as raw findings (not yet compiled) so the deep pass can
    # hand each one to the verifier before it is turned into an observation.
    assessed: list[tuple[Competency, CompetencyFinding | None]] = []
    for competency, outcome in zip(examined, competency_outcomes, strict=True):
        if isinstance(outcome, BaseException):
            logger.warning(
                "competency_assessor_failed",
                interview_id=request.interview_id,
                competency_id=competency.id,
                error_type=type(outcome).__name__,
            )
            assessed.append((competency, None))
        else:
            finding, _ = outcome
            assessed.append((competency, finding))

    if deep:
        assessed = await _verify_all(
            assessed, request.turns, budget=budget, interview_id=request.interview_id
        )

    observations: list[CompetencyObservation] = []
    for competency, maybe_finding in assessed:
        if maybe_finding is None:
            # Never leave it silently absent: a missing competency reads as a
            # competency that was fine, which is worse than one flagged as
            # unassessed.
            observations.append(
                compile_competency(
                    CompetencyFinding(
                        competency_id=competency.id,
                        level=DemonstrationLevel.NOT_ASSESSED,
                        confidence=Confidence.HIGH,
                        summary=(
                            "This competency could not be assessed because the "
                            "analysis step failed."
                        ),
                    ),
                    names.get(competency.id, competency.id),
                    turns_by_id,
                    force_not_assessed=True,
                )
            )
        else:
            observations.append(
                compile_competency(
                    maybe_finding,
                    names.get(maybe_finding.competency_id, maybe_finding.competency_id),
                    turns_by_id,
                )
            )
    observations.extend(
        compile_competency(
            CompetencyFinding(
                competency_id=competency_id,
                level=DemonstrationLevel.NOT_ASSESSED,
                # Certain about the fact, which is about the interview's
                # coverage rather than about the candidate.
                confidence=Confidence.HIGH,
                summary="The interview did not reach a question covering this competency.",
            ),
            names.get(competency_id, competency_id),
            turns_by_id,
            force_not_assessed=True,
        )
        for competency_id in sorted(unexamined)
    )

    # The report field is already optional, so a failed profiler just leaves it
    # unset rather than failing the run over a lens that isn't the point of it.
    try:
        communication_finding, _ = await communication_task
        communication = compile_communication(communication_finding, request.turns, turns_by_id)
    except Exception as exc:
        logger.warning(
            "communication_profiler_failed",
            interview_id=request.interview_id,
            error_type=type(exc).__name__,
        )
        communication = None

    # No graph beats a failed run: it is a nice-to-have on top of the report,
    # not something a recruiter reads directly.
    try:
        graph_finding, _ = await graph_task
    except Exception as exc:
        logger.warning(
            "graph_builder_failed",
            interview_id=request.interview_id,
            error_type=type(exc).__name__,
        )
        graph_finding = None

    # Wave 2 — the narrative, written knowing what the readers found. Still
    # fatal: the executive summary is the thing a recruiter actually reads, and
    # there is no degraded version of a report with none.
    try:
        narrative, narrative_record = await write_narrative(
            candidate_name=request.candidate_name,
            role=request.role_spec,
            findings_summary=_findings_summary(observations),
            communication_summary=(
                f"{communication.structure} {communication.clarity}"
                if communication
                else "Not established from this interview."
            ),
            not_assessed=(
                "\n".join(f"- {names.get(cid, cid)}" for cid in sorted(unexamined))
                or "Everything planned was covered."
            ),
            turns=request.turns,
            budget=budget,
            deep=deep,
        )
    except Exception as exc:
        raise AnalysisError("narrative writer failed", interview_id=request.interview_id) from exc

    report = compile_report(
        interview_id=request.interview_id,
        candidate_name=request.candidate_name,
        role=request.role_spec,
        narrative=narrative,
        competencies=observations,
        communication=communication,
        turns_by_id=turns_by_id,
        duration_seconds=request.duration_seconds,
    )
    report.generation = GenerationMetadata(
        model=narrative_record.model,
        prompt_version=narrative_record.prompt_version,
        input_tokens=sum(r.input_tokens for r in budget.records),
        output_tokens=sum(r.output_tokens for r in budget.records),
        cost_usd=budget.spent_usd,
        latency_ms=max((r.latency_ms for r in budget.records), default=0),
        attempts=narrative_record.attempts,
    )

    graph = (
        KnowledgeGraph(interview_id=request.interview_id)
        if graph_finding is None
        else compile_graph(graph_finding, request.interview_id, turns_by_id)
    )

    logger.info(
        "analysis_completed",
        interview_id=request.interview_id,
        competencies=len(report.competencies),
        evidence_spans=sum(len(o.evidence) for o in report.competencies),
        graph_nodes=len(graph.nodes),
        cost_usd=round(budget.spent_usd, 4),
    )
    return AnalysisResult(
        report=report,
        graph=graph,
        call_records=budget.records,
        total_cost_usd=budget.spent_usd,
    )


__all__ = ["MIN_CANDIDATE_WORDS", "AnalysisInput", "AnalysisResult", "analyse_interview"]
