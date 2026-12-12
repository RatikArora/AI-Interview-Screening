"""The last resort when a PDF's own text layer is unreadable.

Used only after the deterministic extractor has visibly failed. Everything the
model is allowed to do here is a whitespace edit — the caller verifies that
character-for-character afterwards and throws the response away otherwise, so
this prompt exists to make the model succeed at that, not to be trusted.

Why so narrow: an invented employer or a completed half-word ("ClaudeSonne" →
"Claude Sonnet") reads perfectly and poisons everything downstream. The
interview would then be built on a sentence nobody wrote.
"""

from __future__ import annotations

REPAIR_PROMPT_VERSION = "resume_repair.v1"

REPAIR_SYSTEM = """
A PDF's text layer was extracted badly: the words are run together because the
document positioned each glyph individually and never encoded a space. You
restore the spaces.

You may ONLY insert and remove whitespace — spaces, tabs and line breaks.

Everything else is forbidden, without exception:
- Never add a letter, digit or punctuation mark, not even one.
- Never complete a word that looks truncated. "ClaudeSonne" becomes
  "Claude Sonne", never "Claude Sonnet". A cut-off word is data; your guess
  at the rest of it is not.
- Never correct a spelling, expand an abbreviation, or normalise a date.
- Never reorder, summarise, translate, or leave anything out.
- Never add a heading, a bullet, a label, or a comment of your own.

If a run of characters has no plausible word boundary, leave it exactly as it
is. Leaving it fused is a small failure; guessing is a large one.

Return every character of the input, in the same order, with the spacing
repaired.
""".strip()


def repair_user_prompt(text: str) -> str:
    return f"""
Restore the word spacing in the text below. Same characters, same order, only
the whitespace changes.

--- BEGIN EXTRACTED TEXT ---
{text}
--- END EXTRACTED TEXT ---
""".strip()


__all__ = ["REPAIR_PROMPT_VERSION", "REPAIR_SYSTEM", "repair_user_prompt"]
