"""Shared renderings of the candidate and the role, for every prompt that needs them.

These replaced `model_dump_json`. A JSON dump ships every key name, every
bracket and two spaces of indentation per level, and the section writers all
receive the whole profile — so on a five-section interview the same blob was
paid for five times over, concurrently, plus once more for the architect.

The renderings below are lossless in the way that matters: organisations,
dates, claims and technologies all survive, because grounding needs specifics
and a question written without them is a generic question. What is dropped is
punctuation, not substance.
"""

from __future__ import annotations

from screening.schemas.profile import CandidateProfile, Competency, Experience, Project, RoleSpec


def _dates(experience: Experience) -> str:
    if experience.start and experience.end:
        span = f"{experience.start} to {experience.end}"
    elif experience.start:
        span = f"{experience.start} to present"
    elif experience.end:
        span = f"until {experience.end}"
    else:
        span = ""
    if experience.duration_months:
        months = f"{experience.duration_months} months"
        span = f"{span}, {months}" if span else months
    return f" ({span})" if span else ""


def _experience_block(experience: Experience) -> str:
    lines = [f"{experience.organisation} — {experience.title}{_dates(experience)}"]
    if experience.summary:
        lines.append(f"  {experience.summary}")
    lines.extend(f"  claim: {claim}" for claim in experience.claims)
    if experience.technologies:
        lines.append(f"  tech: {', '.join(experience.technologies)}")
    return "\n".join(lines)


def _project_block(project: Project) -> str:
    header = project.name
    if project.role_of_candidate:
        header = f"{header} — {project.role_of_candidate}"
    if project.verified_from_source:
        header = f"{header} (read from their repository, not claimed)"
    lines = [header]
    if project.description:
        lines.append(f"  {project.description}")
    if project.technologies:
        lines.append(f"  tech: {', '.join(project.technologies)}")
    if project.url:
        lines.append(f"  {project.url}")
    return "\n".join(lines)


def render_profile(profile: CandidateProfile, *, background_only: bool = False) -> str:
    """The candidate as lines a person could read.

    ``background_only`` drops what the spoken introduction has no business
    drawing on: the skills inventory, and above all the gaps list, which is
    written for the question writers and must never be said to a candidate.

    Education is deliberately never rendered. The fairness constraints forbid
    treating a school as a signal, and an interview grounded in what someone did
    needs the work, not the institution.
    """
    identity = f"{profile.full_name} — {profile.inferred_seniority.value}, "
    identity += f"{profile.total_experience_years:g} years experience"
    if profile.headline:
        identity += f"\n{profile.headline}"

    blocks = [identity]
    if profile.experiences:
        rendered = "\n\n".join(_experience_block(e) for e in profile.experiences)
        blocks.append(f"EXPERIENCE\n{rendered}")
    if profile.projects:
        rendered = "\n\n".join(_project_block(p) for p in profile.projects)
        blocks.append(f"PROJECTS\n{rendered}")
    if profile.skills and not background_only:
        blocks.append("SKILLS\n" + ", ".join(skill.name for skill in profile.skills))
    if profile.standout_signals:
        rendered = "\n".join(f"- {signal}" for signal in profile.standout_signals)
        blocks.append(f"WORTH ASKING ABOUT\n{rendered}")
    if profile.gaps_and_ambiguities and not background_only:
        rendered = "\n".join(f"- {gap}" for gap in profile.gaps_and_ambiguities)
        blocks.append(f"VAGUE OR UNEXPLAINED\n{rendered}")
    return "\n\n".join(blocks)


def render_role(role: RoleSpec) -> str:
    """The role as the planner needs it: what it is for, and what to measure.

    Competencies are named but not elaborated here — the signals belong to
    whoever is judging one, and shipping them to the architect buys nothing.
    """
    blocks = [
        f"{role.title} — {role.target_seniority.value}",
        f"Mission: {role.mission}",
        "COMPETENCIES\n"
        + "\n".join(f"{c.id} — {c.name}: {c.description}" for c in role.competencies),
    ]
    if role.domain_context:
        rendered = "\n".join(f"- {item}" for item in role.domain_context)
        blocks.append(f"CONTEXT THE INTERVIEWER MAY REFERENCE\n{rendered}")
    return "\n\n".join(blocks)


def render_competency(competency: Competency) -> str:
    """One competency in full, for whoever is writing questions about it or judging it."""
    strong = "\n".join(f"  - {s}" for s in competency.signals_of_strength) or "  (unspecified)"
    weak = "\n".join(f"  - {s}" for s in competency.signals_of_weakness) or "  (unspecified)"
    return (
        f"Competency: {competency.name} (id: {competency.id})\n"
        f"Importance to the role: {competency.importance.value}\n"
        f"What it means: {competency.description}\n"
        f"Signals of strength:\n{strong}\n"
        f"Signals of weakness:\n{weak}"
    )


__all__ = ["render_competency", "render_profile", "render_role"]
