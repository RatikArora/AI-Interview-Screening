"""How a recruiter shapes one interview: difficulty, focus, and a free note.

These three are stored on the interview as first-class controls, but downstream
they collapse into a single brief string. Everything that already threaded the
free-text ``recruiter_notes`` — the preparation agents, the live interviewer —
keeps taking one string; it just carries the difficulty dial and the focus tags
folded in ahead of the note. One renderer, called wherever the interview row is
read, is what keeps the two call sites (preparation and the live session) from
drifting apart.
"""

from __future__ import annotations

from enum import StrEnum


class Difficulty(StrEnum):
    """How demanding the interview should be.

    STANDARD is the interview the system already ran. EASY lowers the bar for
    demos and early-career screens; HARD and EXPERT raise it. None of them touch
    the conduct rules: an EXPERT interview is harder, not ruder, an EASY one is
    gentler, not a giveaway, and every fairness and no-verdict limit still holds.
    """

    EASY = "easy"
    STANDARD = "standard"
    HARD = "hard"
    EXPERT = "expert"


# Prose, not parameters: difficulty steers how hard the questions probe and how
# the live interviewer presses, through the same brief channel the free note
# uses. STANDARD contributes nothing — it is the unmodified baseline.
_DIFFICULTY_DIRECTIVE: dict[Difficulty, str] = {
    Difficulty.EASY: (
        "Run this at an easy, friendly bar. Ask simple, open questions about what "
        "they did and how it went: what they built, what their part was, what was "
        "tricky. Keep each question short and to one idea. Do not press for "
        "numbers, trade-offs or edge cases, and accept a reasonable answer the "
        "first time. Any code question is a plain read of what is on screen: "
        "what does this code do, and what would you rename or tidy. Never ask "
        "them to optimise, debug in their head, or reason about complexity."
    ),
    Difficulty.STANDARD: "",
    Difficulty.HARD: (
        "Run this at a hard bar. Do not accept a label or a generality where a "
        "specific belongs — press for the actual decision, the number, the "
        "trade-off, every time. When an answer stays shallow, probe once more "
        "before moving on."
    ),
    Difficulty.EXPERT: (
        "Run this at an expert, senior bar. Assume nothing: treat every "
        "substantial claim as something to verify rather than accept, and follow "
        "up adversarially when an answer is hand-wavy — ask how they know, what "
        "would break it, what they ruled out. A genuinely strong candidate "
        "should find this demanding; a weak one should have nowhere to hide."
    ),
}


def _coerce(difficulty: str | Difficulty | None) -> Difficulty:
    """A stored string, an enum, or nothing — all resolve to a level.

    The column is nullable and holds a bare string, and older rows predate it
    entirely; anything unrecognised is the harmless baseline, never an error
    that would fail a preparation run over a typo.
    """
    if isinstance(difficulty, Difficulty):
        return difficulty
    try:
        return Difficulty(difficulty) if difficulty else Difficulty.STANDARD
    except ValueError:
        return Difficulty.STANDARD


def render_interview_brief(
    difficulty: str | Difficulty | None,
    focus_areas: list[str] | None,
    notes: str | None,
) -> str | None:
    """Fold the three controls into one brief, or None when there is nothing to say.

    Order is deliberate: the difficulty posture first (it colours everything),
    then the areas to weight, then the recruiter's own words last so they have
    the final say on specifics.
    """
    parts: list[str] = []

    directive = _DIFFICULTY_DIRECTIVE[_coerce(difficulty)]
    if directive:
        parts.append(directive)

    weighted = [area.strip() for area in (focus_areas or []) if area.strip()]
    if weighted:
        parts.append("Weight these areas more heavily than the rest: " + ", ".join(weighted) + ".")

    note = (notes or "").strip()
    if note:
        parts.append(note)

    return "\n\n".join(parts) if parts else None


__all__ = ["Difficulty", "render_interview_brief"]
