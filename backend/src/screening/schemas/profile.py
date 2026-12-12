"""Structured understanding of a candidate and the role they applied for.

These are the outputs of the first half of the preparation pipeline. They exist
so the blueprint generator reasons over clean structure rather than raw résumé
text, and so the interviewer can reference specifics ("the billing migration at
Acme") instead of asking anyone to introduce themselves.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from screening.schemas.common import (
    Confidence,
    GenerationMetadata,
    RoleFamily,
    SeniorityLevel,
    StrictModel,
)

EXCERPT_MAX_CHARS = 600


class SourceRef(StrictModel):
    """Where a parsed fact came from, so nothing in a report is unattributable."""

    document: str = Field(description="resume | job_description | github | recruiter_notes")
    excerpt: str = Field(description="Verbatim supporting text")

    @field_validator("excerpt")
    @classmethod
    def _trim(cls, value: str) -> str:
        """Shorten an over-long quote rather than reject the profile it supports.

        A cap on this field was worth a retry until a real résumé hit it: the
        model quoted a whole role, forty characters over, and did the same
        thing on all three attempts — so one long quotation threw away every
        other fact on the CV and failed the interview outright. The excerpt is
        provenance for a human to check, and a truncated quote still points at
        the right paragraph.
        """
        if len(value) <= EXCERPT_MAX_CHARS:
            return value
        return value[: EXCERPT_MAX_CHARS - 1].rstrip() + "…"


class Experience(StrictModel):
    organisation: str
    title: str
    start: str | None = Field(default=None, description="ISO-ish, e.g. 2021-03; null if unstated")
    end: str | None = Field(default=None, description="null means present or unstated")
    duration_months: int | None = Field(default=None, ge=0, le=720)
    summary: str = Field(max_length=1200)
    technologies: list[str] = Field(default_factory=list)
    # Achievements phrased as the candidate stated them; the interview exists to
    # test whether they can defend these.
    claims: list[str] = Field(default_factory=list, max_length=10)
    source: SourceRef | None = None


class Project(StrictModel):
    name: str
    description: str = Field(max_length=1200)
    role_of_candidate: str | None = None
    technologies: list[str] = Field(default_factory=list)
    url: str | None = None
    # Set when read from a linked repository rather than claimed on the résumé.
    verified_from_source: bool = False


class Skill(StrictModel):
    name: str
    # Evidence-backed rather than self-reported, where possible.
    evidence: list[str] = Field(default_factory=list, max_length=5)
    years: float | None = Field(default=None, ge=0, le=60)
    confidence: Confidence = Confidence.MEDIUM


class Education(StrictModel):
    institution: str
    qualification: str | None = None
    field_of_study: str | None = None
    end_year: int | None = Field(default=None, ge=1950, le=2100)


class CandidateLinks(StrictModel):
    """Links the candidate printed on their own CV.

    There is deliberately no LinkedIn field. Scraping LinkedIn breaches their
    terms of service and gets our IPs blocked, so the field does not exist —
    otherwise its presence invites someone to eventually fetch it. Do not add it.
    """

    github: str | None = None
    portfolio: str | None = None
    other: list[str] = Field(default_factory=list, max_length=5)


class CandidateProfile(StrictModel):
    """Everything the interviewer knows before the candidate says a word."""

    full_name: str
    headline: str | None = Field(default=None, max_length=200)
    total_experience_years: float = Field(ge=0, le=60)
    inferred_seniority: SeniorityLevel
    experiences: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    # Read off the CV so a recruiter never retypes what is already printed on
    # it; a forgotten GitHub link silently costs the candidate their code
    # questions.
    links: CandidateLinks | None = None

    # Deliberately narrow openings for the interviewer.
    standout_signals: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Genuinely notable, specific things worth asking about",
    )
    gaps_and_ambiguities: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Vague claims or unexplained gaps that questions should probe",
    )
    generation: GenerationMetadata | None = None

    @model_validator(mode="after")
    def _require_something_to_talk_about(self) -> CandidateProfile:
        if not (self.experiences or self.projects):
            raise ValueError("profile must contain at least one experience or project")
        return self


class RequirementImportance(StrEnum):
    MUST_HAVE = "must_have"
    STRONG_PLUS = "strong_plus"
    NICE_TO_HAVE = "nice_to_have"


class Competency(StrictModel):
    """A thing the interview is trying to measure.

    Competencies are the join key between the job description, the questions,
    and the final report: every question maps to at least one, and every report
    finding rolls up to one.
    """

    id: str = Field(pattern=r"^[a-z0-9_]{2,48}$")
    name: str
    description: str = Field(max_length=600)
    importance: RequirementImportance = RequirementImportance.MUST_HAVE
    # What "good" looks like at the target level, used by the analysis stage.
    signals_of_strength: list[str] = Field(default_factory=list, max_length=6)
    signals_of_weakness: list[str] = Field(default_factory=list, max_length=6)


class RoleSpec(StrictModel):
    """Structured understanding of the job description."""

    title: str
    role_family: RoleFamily
    target_seniority: SeniorityLevel
    mission: str = Field(max_length=1500, description="What this person is hired to accomplish")
    competencies: list[Competency] = Field(min_length=1, max_length=12)
    domain_context: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Company/product specifics the interviewer may reference",
    )
    generation: GenerationMetadata | None = None

    @model_validator(mode="after")
    def _unique_competency_ids(self) -> RoleSpec:
        ids = [c.id for c in self.competencies]
        if len(ids) != len(set(ids)):
            raise ValueError("competency ids must be unique within a role")
        return self


class FitAssessment(StrictModel):
    """Pre-interview read of profile against role, used only to aim questions.

    This is explicitly *not* a score and never reaches the recruiter report.
    Its job is to decide where the interview should spend its limited minutes.
    """

    covered_competencies: list[str] = Field(default_factory=list)
    unproven_competencies: list[str] = Field(default_factory=list)
    areas_to_probe: list[str] = Field(default_factory=list, max_length=8)


__all__ = [
    "CandidateLinks",
    "CandidateProfile",
    "Competency",
    "Education",
    "Experience",
    "FitAssessment",
    "Project",
    "RequirementImportance",
    "RoleSpec",
    "Skill",
    "SourceRef",
]
