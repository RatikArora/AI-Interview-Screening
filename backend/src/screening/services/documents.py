"""Getting text out of the files recruiters actually have.

Extraction is kept separate from interview creation, and returns text rather
than storing it. A recruiter can then see what we read before spending a
preparation run on it — which matters because a résumé that extracts badly
produces an interview built on nothing, and that failure is invisible until a
candidate is already on the call.

Deliberately no OCR. A scanned résumé extracts to nothing here and says so,
which is a better outcome than a plausible-looking page of OCR noise silently
becoming the basis for someone's interview.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from screening.core.errors import ValidationError
from screening.core.logging import get_logger
from screening.services.links import as_text_block, harvest

if TYPE_CHECKING:
    from pdfplumber.page import Page

    from screening.llm.base import CostBudget

logger = get_logger(__name__)

# Comfortably above any real résumé. A larger file is a portfolio PDF or a
# mistake, and either way we should not be parsing it.
MAX_FILE_BYTES = 10 * 1024 * 1024

# Below this, extraction produced nothing usable — an image-only PDF, a
# corrupt file, or the wrong document entirely.
MIN_EXTRACTED_CHARS = 200

# Applied only when the default tolerance has visibly fused words together.
# Low enough to recover glyph-positioned text, high enough not to split
# ordinary kerned words when it is wrongly applied.
TIGHT_X_TOLERANCE = 2.0
# A run of this many characters with no break is not a word.
FUSED_TOKEN_CHARS = 25
# One long token is a URL; several mean the spaces are missing throughout.
FUSED_TOKEN_COUNT = 3
# How much of plain extraction's text a column split has to preserve before it
# is believed. Well short of 1.0 because cropping legitimately reflows
# hyphenation and line breaks; far above what a mid-line slice would leave.
WORD_RETENTION_FLOOR = 0.97
# A correct split still costs one word: the full-width header above the columns
# straddles the gutter and is cut in half. More than one means the crop is
# landing inside body text, line after line.
MAX_BOUNDARY_WORD_LOSS = 1

# Above this the repair round-trip is the risk rather than the fix: models copy
# a few thousand characters back verbatim reliably and a long document not at
# all, and a truncated response would be rejected anyway. Comfortably larger
# than a three-page CV.
MAX_REPAIR_CHARS = 12_000
REPAIR_MAX_OUTPUT_TOKENS = 8_000
# Respacing changes no characters, so this is near 1.0 by construction. The
# slack is for the unmapped-glyph noise the model drops on the way through.
REPAIR_RETENTION_FLOOR = 0.98

# Icon fonts in résumé templates leave these behind when a glyph has no
# Unicode mapping — a phone or LinkedIn icon arriving as "(cid:132)". Noise in
# a document that is about to be read by a model.
_UNMAPPED_GLYPH = re.compile(r"\(cid:\d+\)")

SUPPORTED_SUFFIXES = (".pdf", ".docx", ".txt", ".md")

# Wider than a normal inter-word space, narrower than a genuine column
# gutter — chosen so ordinary justified body text never trips column
# detection.
_COLUMN_GAP_PT = 24.0

# A couple of lines happening to share a gap could be coincidence (a
# colon-aligned label, say); several lines agreeing on the same gap is a
# real column boundary.
_MIN_COLUMN_VOTES = 3


def extract_text(filename: str, data: bytes) -> str:
    """Return the text of a résumé, or fail with something a human can act on."""
    if len(data) > MAX_FILE_BYTES:
        raise ValidationError(
            f"that file is {len(data) // 1_000_000} MB; the limit is "
            f"{MAX_FILE_BYTES // 1_000_000} MB"
        )

    lowered = filename.lower()
    if lowered.endswith(".pdf"):
        text = _from_pdf(data)
    elif lowered.endswith(".docx"):
        text = _from_docx(data)
    elif lowered.endswith((".txt", ".md")):
        text = data.decode("utf-8", errors="replace")
    else:
        raise ValidationError(
            f"cannot read {filename}. Supported types: {', '.join(SUPPORTED_SUFFIXES)}"
        )

    cleaned = _tidy(text)
    if len(cleaned) < MIN_EXTRACTED_CHARS:
        raise ValidationError(
            f"only {len(cleaned)} characters could be read from {filename}. If it is a "
            "scan or an image, please paste the text instead."
        )

    # Links are harvested separately and appended, because a hyperlinked word
    # keeps its address in an annotation that `extract_text` never sees. One
    # real CV carried eight — a GitHub profile, three repositories, a LinkedIn —
    # and produced not one URL here, so the candidate got no code questions.
    links = harvest(filename, data, cleaned)
    if links:
        cleaned = f"{cleaned}\n{as_text_block(links)}"
    logger.info(
        "resume_extracted",
        filename=filename,
        characters=len(cleaned),
        links_found=len(links.all),
        github_links=len(links.github),
    )
    return cleaned


class _RepairedText(BaseModel):
    """The repair agent's whole output. JSON only so it survives the gateway."""

    text: str


async def extract_text_with_repair(
    filename: str, data: bytes, *, budget: CostBudget | None = None
) -> str:
    """``extract_text``, with a model called in only when the text is unusable.

    The deterministic path handles every résumé we have seen. This exists for
    the one that arrives fused anyway — and it costs nothing on the documents
    that parse, because it is never reached.
    """
    text = extract_text(filename, data)
    if not _looks_fused(text):
        return text
    return await repair_extraction(text, budget=budget)


async def repair_extraction(text: str, *, budget: CostBudget | None = None) -> str:
    """Re-space fused extraction output, or return it untouched.

    The model is allowed to insert and remove whitespace and nothing else, and
    that is *verified* rather than requested: a word it invented would read
    perfectly and become a question asked of a real candidate about work they
    never did. So the repaired text is accepted only if its non-space
    characters are a sub-multiset of the original's — inventing anything at all
    pushes some character's count above what went in — and only if almost all
    of them survived, since deletion is the other way to end up with a
    plausible document that isn't this person's.

    Never raises. Every failure path returns the original text, because a fused
    résumé is still a worse-but-real input, and preparation from it is better
    than an interview that could not be created at all.
    """
    if len(text) > MAX_REPAIR_CHARS:
        return text

    from screening.core.config import settings
    from screening.llm.base import CostBudget
    from screening.llm.gateway import generate_structured
    from screening.llm.models import Tier
    from screening.llm.prompts.documents import (
        REPAIR_PROMPT_VERSION,
        REPAIR_SYSTEM,
        repair_user_prompt,
    )

    budget = budget or CostBudget(
        limit_usd=settings.max_prep_cost_usd, purpose="document_repair", max_calls=1
    )
    try:
        repaired, _ = await generate_structured(
            _RepairedText,
            system=REPAIR_SYSTEM,
            user=repair_user_prompt(text),
            purpose="repair_extraction",
            prompt_version=REPAIR_PROMPT_VERSION,
            budget=budget,
            tier=Tier.FAST,
            max_output_tokens=REPAIR_MAX_OUTPUT_TOKENS,
            temperature=0.0,
        )
    except Exception as exc:
        logger.warning("resume_repair_failed", error_type=type(exc).__name__)
        return text

    candidate = _tidy(repaired.text)
    if not _is_whitespace_only_edit(candidate, text):
        logger.warning("resume_repair_rejected_altered_text", characters=len(candidate))
        return text
    if _looks_fused(candidate):
        logger.info("resume_repair_incomplete", characters=len(candidate))

    logger.info("resume_repaired", before=len(text), after=len(candidate))
    return candidate


def _is_whitespace_only_edit(candidate: str, original: str) -> bool:
    """Whether ``candidate`` could have been produced from ``original`` by respacing."""
    wanted = Counter("".join(original.split()))
    got = Counter("".join(candidate.split()))
    # Counter subtraction keeps only positive counts, so a non-empty result is
    # exactly "the model emitted a character more often than it was given" —
    # which is the only way to invent a word without deleting another.
    if got - wanted:
        return False
    return sum(got.values()) >= REPAIR_RETENTION_FLOOR * sum(wanted.values())


def _from_pdf(data: bytes) -> str:
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join(_extract_page(page) for page in pdf.pages)
    except Exception as exc:
        raise ValidationError(f"that PDF could not be read: {exc}") from exc


def _page_text(page: Page) -> str:
    """One page's text, with word spacing recovered when the PDF lacks it.

    Some generators — LaTeX résumé templates especially — position each glyph
    without ever encoding a space character. pdfplumber infers word breaks
    from horizontal gaps, and at its default tolerance those documents come
    out as "Engineeredaproduction-graderealtimesystem": technically all the
    words, useless to everything downstream. A tighter tolerance recovers
    them, but applying it everywhere would split ordinary kerned text
    mid-word, so it is used only when the default has visibly failed.
    """
    text = page.extract_text() or ""
    if _looks_fused(text):
        text = page.extract_text(x_tolerance=TIGHT_X_TOLERANCE) or text
    return text


def _looks_fused(text: str) -> bool:
    """Long unbroken alphabetic runs mean the spaces were never there."""
    return sum(1 for token in text.split() if len(token) > FUSED_TOKEN_CHARS) >= FUSED_TOKEN_COUNT


def _preserves_words(candidate: str, reference: str) -> bool:
    """Whether a re-extraction kept what plain extraction already found.

    The guarantee behind column splitting. A CV with right-aligned dates
    presents a wide, consistent vertical gap that looks exactly like a
    gutter — and cropping at it slices every line of the document in half,
    losing the middle of each one. That failure is silent and produces
    plausible-looking output, so a split is only trusted when it can be shown
    to have dropped almost nothing.

    "Almost" is doing real work. A genuinely two-column résumé still has a
    full-width header — a name and a title above both columns — and the crop
    cuts one of its words in two, so "Backend" survives as "Bac" and "kend"
    and neither half is a word. Exactly one loss like that is the expected
    cost of a correct split. Mid-line slicing, the failure this exists to
    catch, cuts every line and loses many.

    Hence an absolute allowance as well as a ratio: on a short document one
    lost word is already 3% of the text, so the ratio alone would reject
    correct splits on anything brief.
    """
    wanted = {w for w in reference.lower().split() if len(w) > 3}
    if not wanted:
        return True

    lost = wanted - {w for w in candidate.lower().split() if len(w) > 3}
    if len(lost) <= MAX_BOUNDARY_WORD_LOSS:
        return True
    return len(wanted - lost) / len(wanted) >= WORD_RETENTION_FLOOR


def _extract_page(page: Page) -> str:
    """Extract one page, splitting it into columns only when that loses nothing.

    A genuinely two-column résumé read top-to-bottom by y-coordinate — what a
    column-blind extractor does — interleaves the columns into nonsense: half
    a job title from the left, then a skill from the right, then the rest of
    the title. Cropping each column fixes that.

    But most résumés are one column with right-aligned dates, and that looks
    identical to a gutter from the geometry alone. So the split is attempted,
    then checked against plain extraction, and discarded unless it preserved
    the text. Guessing wrong in that direction mangles the whole document.
    """
    plain = _page_text(page)
    parts = [plain]

    split_x = _column_split(page)
    if split_x is not None:
        left = page.crop((0, 0, split_x, page.height))
        right = page.crop((split_x, 0, page.width, page.height))
        columns = f"{_page_text(left)}\n{_page_text(right)}"
        if _preserves_words(columns, plain):
            parts = [columns]
        else:
            logger.info("column_split_discarded_lossy", split_x=round(split_x))

    # Résumés put dates and employers in tables often enough that skipping
    # them loses exactly the specifics an interview is supposed to be built
    # on — and a table's flowing text is exactly what column splitting can't
    # fix, since a row's cells are three or four clusters, not two.
    for table in page.extract_tables():
        for row in table:
            cells = [cell.strip() for cell in row if cell and cell.strip()]
            if cells:
                parts.append(" | ".join(cells))

    return "\n".join(parts)


def _column_split(page: Page) -> float | None:
    """Return the x-coordinate of a two-column gutter, or None for one column.

    A résumé's name and title usually sit in a header that spans the full
    page width above the columns, so the gutter can't be found by looking for
    one empty band running down the whole page — that header line fills it.
    Instead, each line is checked for its own internal gap, and a gutter
    position that several lines agree on is treated as a real column
    boundary; the header simply doesn't get a vote.
    """
    lines: dict[int, list[Any]] = {}
    for word in page.extract_words():
        # Words on the same visual line land within a point or two of each
        # other's baseline, not exactly on it.
        key = round(word["top"] / 3)
        lines.setdefault(key, []).append(word)

    gutters: list[float] = []
    for line_words in lines.values():
        ordered = sorted(line_words, key=lambda w: w["x0"])
        for left_word, right_word in pairwise(ordered):
            gap = right_word["x0"] - left_word["x1"]
            if gap >= _COLUMN_GAP_PT:
                gutters.append((left_word["x1"] + right_word["x0"]) / 2)

    if len(gutters) < _MIN_COLUMN_VOTES:
        return None

    gutters.sort()
    split_x = gutters[len(gutters) // 2]
    if not (page.width * 0.2 < split_x < page.width * 0.8):
        return None
    if sum(1 for g in gutters if abs(g - split_x) < _COLUMN_GAP_PT) < _MIN_COLUMN_VOTES:
        return None
    return split_x


def _from_docx(data: bytes) -> str:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ValidationError(f"that Word document could not be read: {exc}") from exc

    parts = [paragraph.text for paragraph in document.paragraphs]
    # Résumés put dates and employers in tables often enough that skipping them
    # loses exactly the specifics the interview is supposed to be built on.
    parts.extend(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    return "\n".join(parts)


def _tidy(text: str) -> str:
    """Collapse the whitespace PDF extraction leaves behind.

    Not cosmetic: a résumé arriving with a blank line between every line of text
    is mostly newlines by token count, and those are tokens paid for on every
    preparation call that sees it.
    """
    text = _UNMAPPED_GLYPH.sub(" ", text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


__all__ = [
    "MAX_FILE_BYTES",
    "MAX_REPAIR_CHARS",
    "MIN_EXTRACTED_CHARS",
    "SUPPORTED_SUFFIXES",
    "extract_text",
    "extract_text_with_repair",
    "repair_extraction",
]
