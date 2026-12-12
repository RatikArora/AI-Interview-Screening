"""The interview preparation pipeline.

Runs once per interview, minutes before the candidate joins, and does all the
thinking the live interview cannot afford. Latency is irrelevant here; quality
and cost control are not.

    resume ──> extract_profile -+
                                +--> plan_interview --+--> write_section (xN) -+
    JD     ──> extract_role   --+                     +--> write_voice --------+--> compile

Three waves. The two extractions are independent and run together. The
architect needs both. The section writers and the voice writer all depend only
on the plan, so they fan out concurrently — which is why interview length
barely affects preparation wall time.

The GitHub fetch rides along with wave 1 when a link was supplied, and
otherwise waits for the résumé parse to produce one — a wave of latency, paid
only by the runs that would previously have got no code at all.

Nothing here is a single large model call. See ``agents`` for tier choices.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import NamedTuple

from screening.core.config import settings
from screening.core.errors import PreparationError
from screening.core.logging import get_logger
from screening.llm.base import CallRecord, CostBudget
from screening.schemas.blueprint import CodeSnippet, InterviewBlueprint, SectionKind
from screening.schemas.common import GenerationMetadata, RoleFamily
from screening.schemas.drafts import (
    BlueprintDraft,
    DraftSection,
    InterviewPlan,
    PlannedSection,
    SectionQuestions,
)
from screening.schemas.profile import CandidateProfile, RoleSpec
from screening.services.code_sources import fetch_recent_code
from screening.services.code_sources.github import username_from
from screening.services.preparation.agents import (
    extract_profile,
    extract_role,
    plan_interview,
    write_section,
    write_voice,
)
from screening.services.preparation.compiler import compile_blueprint, trim_plan_to_budget

logger = get_logger(__name__)

# Families where the candidate writes code as part of the job, and so can be
# asked to defend a file of their own.
_CODE_FAMILIES = frozenset({RoleFamily.ENGINEERING, RoleFamily.QUALITY})

# Documents longer than this are almost always extraction artefacts (a PDF that
# parsed three times over). Truncating protects the token bill.
MAX_DOCUMENT_CHARS = 40_000


@dataclass(slots=True)
class PreparationInput:
    interview_id: str
    resume_text: str
    job_description: str
    role_title: str
    total_minutes: int = 25
    recruiter_notes: str | None = None
    # Already-parsed competencies for a registry role. The job description does
    # not change between candidates, so neither does its competency structure —
    # re-deriving it for the fifth applicant to the same opening is money spent
    # to reach the answer we already have on file.
    known_role_spec: RoleSpec | None = None
    # Optional throughout. A candidate without public code must get an equally
    # strong interview, not a thinner one — public code correlates with spare
    # time at least as much as with ability.
    github_url: str | None = None


@dataclass(slots=True)
class PreparationResult:
    profile: CandidateProfile
    role_spec: RoleSpec
    blueprint: InterviewBlueprint
    call_records: list[CallRecord] = field(default_factory=list)
    total_cost_usd: float = 0.0
    # Titles of planned sections whose writer failed and were left out of the
    # blueprint. Non-empty means this is a degraded run — still worth serving,
    # but a caller that surfaces this can flag it rather than let it pass for
    # a full interview.
    dropped_sections: list[str] = field(default_factory=list)

    @property
    def agent_calls(self) -> int:
        return len(self.call_records)


class GithubLink(NamedTuple):
    url: str
    # "recruiter" or "resume". Carried so the logs say which one was believed
    # when a run comes back with code from the wrong person's account.
    source: str


def select_github_url(supplied: str | None, extracted: str | None) -> GithubLink | None:
    """Which GitHub link to read code from, if any.

    A recruiter who typed a URL has confirmed it belongs to this candidate, so
    it wins outright and is passed through untouched. A link lifted off a résumé
    has been confirmed by nobody, so it is used only in the recruiter's absence
    and only once it parses as an account — an LLM handed a CV occasionally
    returns a project URL, a shortener, or a sentence.
    """
    if supplied:
        return GithubLink(supplied, "recruiter")
    if extracted and username_from(extracted):
        return GithubLink(extracted, "resume")
    return None


async def _no_code() -> list[CodeSnippet]:
    """Placeholder so the gather stays one shape whether or not a link was given."""
    return []


def _metadata(record: CallRecord) -> GenerationMetadata:
    return GenerationMetadata(
        model=record.model,
        prompt_version=record.prompt_version,
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        cost_usd=record.cost_usd,
        latency_ms=record.latency_ms,
        attempts=record.attempts,
    )


async def _role_spec_for(
    request: PreparationInput, job_description: str, *, budget: CostBudget
) -> tuple[RoleSpec, CallRecord | None]:
    """The role's competencies, parsed once per opening rather than per candidate.

    Returns no call record when it was already on file — there was no call to
    record, and inventing one would put a zero-cost row on the ledger.
    """
    if request.known_role_spec is not None:
        logger.info("role_spec_reused", interview_id=request.interview_id)
        return request.known_role_spec, None
    return await extract_role(
        job_description,
        title=request.role_title,
        budget=budget,
        notes=request.recruiter_notes,
    )


async def prepare_interview(
    request: PreparationInput, *, budget: CostBudget | None = None
) -> PreparationResult:
    """Produce a validated interview blueprint from a résumé and a job description.

    A caller that wants the spend ledger even when this raises supplies its own
    budget and reads ``budget.records`` afterwards.
    """
    if not request.resume_text.strip():
        raise PreparationError("résumé text is empty", interview_id=request.interview_id)
    if not request.job_description.strip():
        raise PreparationError("job description is empty", interview_id=request.interview_id)

    budget = budget or CostBudget(limit_usd=settings.max_prep_cost_usd, purpose="preparation")
    resume_text = request.resume_text[:MAX_DOCUMENT_CHARS]
    job_description = request.job_description[:MAX_DOCUMENT_CHARS]

    logger.info(
        "preparation_started",
        interview_id=request.interview_id,
        minutes=request.total_minutes,
    )

    # Wave 1 — independent extraction, plus the GitHub fetch when a link was
    # supplied: it depends on nothing and would otherwise sit in series in
    # front of everything.
    github = select_github_url(request.github_url, None)
    (profile, profile_record), role_pair, snippets = await asyncio.gather(
        extract_profile(resume_text, budget=budget, notes=request.recruiter_notes),
        _role_spec_for(request, job_description, budget=budget),
        fetch_recent_code(github.url) if github else _no_code(),
    )
    role_spec, role_record = role_pair
    profile.generation = _metadata(profile_record)
    if role_record is not None:
        role_spec.generation = _metadata(role_record)

    # The link is usually printed on the CV even when nobody typed it into the
    # form, and a candidate silently losing their code questions to a forgotten
    # field is the worse trade. Best-effort as ever: fetch_recent_code never
    # raises, and no snippets is a perfectly good interview.
    if github is None:
        github = select_github_url(None, profile.links.github if profile.links else None)
        if github is not None:
            snippets = await fetch_recent_code(github.url)
    if github is not None:
        logger.info(
            "github_link_used",
            interview_id=request.interview_id,
            source=github.source,
            snippets=len(snippets),
        )

    # Wave 2 — decide what the interview is about.
    plan, plan_record = await plan_interview(
        profile,
        role_spec,
        total_minutes=request.total_minutes,
        budget=budget,
        notes=request.recruiter_notes,
    )
    _reject_unknown_competencies(plan, role_spec)

    # Trim before fanning out. The architect reliably plans slightly more than
    # the slot holds, and writing a section only to shed it moments later is
    # money spent on output no candidate will ever hear.
    plan, dropped = trim_plan_to_budget(plan, request.total_minutes)
    if dropped:
        logger.info(
            "plan_trimmed_to_budget",
            interview_id=request.interview_id,
            dropped_sections=dropped,
        )

    # Wave 3 — every section and the spoken framing, all at once. This run
    # already cost money by the time it gets here, so gather() rather than a
    # TaskGroup: one section writer failing must not cancel its siblings and
    # throw away output that is fine. The voice writer is its own task,
    # started before the gather so it runs concurrently rather than after.
    voice_task = asyncio.create_task(
        write_voice(
            profile,
            role_spec,
            total_minutes=request.total_minutes,
            first_section_focus=plan.sections[0].focus,
            budget=budget,
        )
    )
    # Exactly one section is handed the code. Giving every writer the same
    # snippets and telling each "attach at most one, if it earns it" made all of
    # them decline independently: four parallel agents, none responsible, and
    # not a single code question in any interview despite the fetch working
    # perfectly every time.
    # Code only belongs in an interview where writing it is the job. An account
    # executive with a public repo should not be asked to defend a side project
    # instead of a deal, and the platform has to serve sales, success, design,
    # finance and people the same way it serves engineers. QA is included
    # because test automation is code they wrote and defend like any other.
    if snippets and role_spec.role_family not in _CODE_FAMILIES:
        logger.info(
            "code_skipped_for_role_family",
            interview_id=request.interview_id,
            role_family=role_spec.role_family.value,
        )
        snippets = []

    code_section = _section_to_carry_code(plan) if snippets else None
    if snippets and code_section is None:
        logger.info("no_section_suitable_for_code", interview_id=request.interview_id)

    section_outcomes: list[
        tuple[SectionQuestions, CallRecord] | BaseException
    ] = await asyncio.gather(
        *(
            write_section(
                planned,
                profile,
                role_spec,
                position=index + 1,
                total_sections=len(plan.sections),
                budget=budget,
                snippets=snippets if index == code_section else None,
                notes=request.recruiter_notes,
            )
            for index, planned in enumerate(plan.sections)
        ),
        return_exceptions=True,
    )

    surviving: list[tuple[PlannedSection, SectionQuestions]] = []
    dropped_sections: list[str] = []
    for planned, outcome in zip(plan.sections, section_outcomes, strict=True):
        if isinstance(outcome, BaseException):
            logger.warning(
                "section_writer_failed",
                interview_id=request.interview_id,
                section_title=planned.title,
                error_type=type(outcome).__name__,
            )
            dropped_sections.append(planned.title)
            continue
        written, _ = outcome
        surviving.append((planned, written))

    # A one-section interview is not an interview, and BlueprintDraft requires
    # at least two anyway — better to say so here than downstream in a
    # validation error that doesn't say which writers failed.
    if len(surviving) < 2:
        raise PreparationError(
            f"only {len(surviving)} of {len(plan.sections)} sections survived writing",
            interview_id=request.interview_id,
        )

    # The voice writer failing is still fatal: there is no interview without an
    # introduction and a closing, and inventing them here would put unreviewed
    # words in the interviewer's mouth.
    try:
        voice, _ = await voice_task
    except Exception as exc:
        raise PreparationError("voice writer failed", interview_id=request.interview_id) from exc

    draft = BlueprintDraft(
        introduction=voice.introduction,
        interviewer_persona=voice.interviewer_persona,
        closing=voice.closing,
        sections=[
            DraftSection(
                kind=planned.kind,
                title=planned.title,
                transition_in=written.transition_in,
                priority=planned.priority,
                questions=written.questions,
            )
            for planned, written in surviving
        ],
    )

    blueprint = compile_blueprint(
        draft,
        interview_id=request.interview_id,
        candidate_name=profile.full_name,
        role_title=role_spec.title or request.role_title,
        role_family=role_spec.role_family,
        target_seniority=role_spec.target_seniority,
        total_minutes=request.total_minutes,
        generation=_metadata(plan_record),
        snippets=snippets,
    )

    records = budget.records
    logger.info(
        "preparation_completed",
        interview_id=request.interview_id,
        sections=len(blueprint.sections),
        questions=sum(len(s.questions) for s in blueprint.sections),
        agent_calls=len(records),
        cost_usd=round(budget.spent_usd, 4),
        dropped_sections=dropped_sections,
    )

    return PreparationResult(
        profile=profile,
        role_spec=role_spec,
        blueprint=blueprint,
        call_records=records,
        total_cost_usd=budget.spent_usd,
        dropped_sections=dropped_sections,
    )


# Where a question about the candidate's own code belongs. Never the opening,
# which exists to settle someone before anything is being assessed, and never
# the closing, which is theirs to ask questions in.
_CODE_SECTION_ORDER = (SectionKind.EXPERIENCE_DEEP_DIVE, SectionKind.COMPETENCY_PROBE)


def _section_to_carry_code(plan: InterviewPlan) -> int | None:
    """Which section gets the snippets, or None if none is suitable."""
    for kind in _CODE_SECTION_ORDER:
        for index, section in enumerate(plan.sections):
            if section.kind is kind:
                return index
    return None


def _reject_unknown_competencies(plan: InterviewPlan, role: RoleSpec) -> None:
    """Fail before spending on section writers if the plan cites a bad id.

    A section written against a competency that does not exist produces a
    report finding that can never roll up to anything, so it is cheaper to stop
    here than to discover it after N parallel writer calls.
    """
    known = {c.id for c in role.competencies}
    unknown = {
        cid for section in plan.sections for cid in section.competency_ids if cid not in known
    }
    if unknown:
        raise PreparationError(
            f"interview plan referenced competencies not in the role: {sorted(unknown)}"
        )


__all__ = [
    "MAX_DOCUMENT_CHARS",
    "GithubLink",
    "PreparationInput",
    "PreparationResult",
    "prepare_interview",
    "select_github_url",
]
