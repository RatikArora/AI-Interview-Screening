"""The preparation agents.

Each function here is one agent: one job, one tier, one small validated output.
They are kept deliberately thin — a prompt, a schema, a tier — so that what an
agent does is obvious from its signature and its tier choice is reviewable.

Tier choices and why:

    extract_profile   FAST       mechanical extraction, easily verified
    extract_role      FAST       same
    plan_interview    WRITER     a short structured plan over a prepared brief
    write_section     WRITER     natural spoken language, runs in parallel
    write_voice       WRITER     natural spoken language

plan_interview was on REASONING until its bill was measured: $0.23 a call
against $0.03, for the same job, on interviews where the section writers do the
work that a candidate actually hears. It reads a rendered profile and role and
returns a handful of section briefs — a shape the writer tier handles reliably.
Move it back by setting ``model_writer``; no code changes.
"""

from __future__ import annotations

from screening.llm.base import CallRecord, CostBudget
from screening.llm.gateway import generate_structured
from screening.llm.models import Tier
from screening.llm.prompts.preparation import (
    ARCHITECT_PROMPT_VERSION,
    ARCHITECT_SYSTEM,
    RESUME_PROMPT_VERSION,
    RESUME_SYSTEM,
    ROLE_PROMPT_VERSION,
    ROLE_SYSTEM,
    SECTION_PROMPT_VERSION,
    SECTION_SYSTEM,
    VOICE_PROMPT_VERSION,
    VOICE_SYSTEM,
    architect_user_prompt,
    resume_user_prompt,
    role_user_prompt,
    section_user_prompt,
    voice_user_prompt,
)
from screening.schemas.blueprint import CodeSnippet, SectionKind
from screening.schemas.drafts import (
    InterviewPlan,
    InterviewVoice,
    PlannedSection,
    SectionQuestions,
)
from screening.schemas.profile import CandidateProfile, RoleSpec


async def extract_profile(
    resume_text: str, *, budget: CostBudget, notes: str | None = None
) -> tuple[CandidateProfile, CallRecord]:
    """Résumé to structured profile."""
    return await generate_structured(
        CandidateProfile,
        system=RESUME_SYSTEM,
        user=resume_user_prompt(resume_text, notes=notes),
        purpose="extract_profile",
        prompt_version=RESUME_PROMPT_VERSION,
        budget=budget,
        tier=Tier.FAST,
        temperature=0.1,
    )


async def extract_role(
    job_description: str, *, title: str, budget: CostBudget, notes: str | None = None
) -> tuple[RoleSpec, CallRecord]:
    """Job description to measurable competencies."""
    return await generate_structured(
        RoleSpec,
        system=ROLE_SYSTEM,
        user=role_user_prompt(job_description, title=title, notes=notes),
        purpose="extract_role",
        prompt_version=ROLE_PROMPT_VERSION,
        budget=budget,
        tier=Tier.FAST,
        temperature=0.1,
    )


async def plan_interview(
    profile: CandidateProfile,
    role: RoleSpec,
    *,
    total_minutes: int,
    budget: CostBudget,
    notes: str | None = None,
) -> tuple[InterviewPlan, CallRecord]:
    """Decide what the interview is about, without writing any questions.

    The output is a few hundred tokens of section briefs, and every question
    written afterwards inherits its quality — so this ran on the strongest model
    until the ledger was read. It was the second most expensive call in the
    system, $0.23 against $0.03, for a small structured decision made over an
    already-summarised profile and role. The questions a candidate hears come
    from the section writers, and those are unchanged.
    """
    return await generate_structured(
        InterviewPlan,
        system=ARCHITECT_SYSTEM,
        user=architect_user_prompt(profile, role, total_minutes=total_minutes, notes=notes),
        purpose="plan_interview",
        prompt_version=ARCHITECT_PROMPT_VERSION,
        budget=budget,
        tier=Tier.WRITER,
        max_output_tokens=3_000,
        temperature=0.5,
    )


# Sections whose questions are not grounded in a specific résumé claim, so the
# strongest writer buys nothing.
_SIMPLE_SECTIONS = frozenset({SectionKind.OPENING, SectionKind.CANDIDATE_QUESTIONS})


async def write_section(
    section: PlannedSection,
    profile: CandidateProfile,
    role: RoleSpec,
    *,
    position: int,
    total_sections: int,
    budget: CostBudget,
    snippets: list[CodeSnippet] | None = None,
    notes: str | None = None,
) -> tuple[SectionQuestions, CallRecord]:
    """Write one section's questions. Safe to run concurrently with its peers.

    The section writers are the whole preparation bill — four of them at the
    writer tier cost more than everything else combined. But two of the four are
    not doing the hard thing: the opening asks what drew someone to the role and
    the closing invites their questions, and neither is grounded in a specific
    claim on the résumé. Those go to the cheap tier. The deep dives, which are
    the reason this product exists, are untouched.
    """
    return await generate_structured(
        SectionQuestions,
        system=SECTION_SYSTEM,
        user=section_user_prompt(
            section,
            profile,
            role,
            position=position,
            total_sections=total_sections,
            snippets=snippets,
            notes=notes,
        ),
        purpose="write_section",
        prompt_version=SECTION_PROMPT_VERSION,
        budget=budget,
        tier=Tier.FAST if section.kind in _SIMPLE_SECTIONS else Tier.WRITER,
        max_output_tokens=6_000,
        temperature=0.7,
    )


async def write_voice(
    profile: CandidateProfile,
    role: RoleSpec,
    *,
    total_minutes: int,
    first_section_focus: str,
    budget: CostBudget,
) -> tuple[InterviewVoice, CallRecord]:
    """Write the introduction, persona and closing."""
    return await generate_structured(
        InterviewVoice,
        system=VOICE_SYSTEM,
        user=voice_user_prompt(
            profile,
            role,
            total_minutes=total_minutes,
            first_section_focus=first_section_focus,
        ),
        purpose="write_voice",
        prompt_version=VOICE_PROMPT_VERSION,
        budget=budget,
        tier=Tier.WRITER,
        max_output_tokens=3_000,
        temperature=0.7,
    )


__all__ = [
    "extract_profile",
    "extract_role",
    "plan_interview",
    "write_section",
    "write_voice",
]
