"""Real PDFs in, real text out — no mocks, because the thing under test is
what a layout-aware library actually does with a page, not whether we called
it correctly.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

from screening.core.errors import ValidationError
from screening.llm import gateway
from screening.services.documents import (
    MAX_REPAIR_CHARS,
    extract_text,
    extract_text_with_repair,
    repair_extraction,
)


def _single_column_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    _, height = letter
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, height - 50, "Bob Jones - Product Manager")
    c.setFont("Helvetica", 11)
    y = height - 90
    for line in [
        "Summary",
        "Product manager with eight years of experience shipping developer tools.",
        "Experience",
        "- Led the onboarding redesign that cut signup drop-off by 30 percent.",
        "- Partnered with engineering to launch the public API in six weeks.",
        "Education",
        "- BA Economics, University of Somewhere, 2012-2016",
    ]:
        c.drawString(72, y, line)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


def _two_column_pdf() -> bytes:
    # A header spanning the full width sits above the columns, same as a real
    # résumé's name/title line — the case that breaks a whole-page gap search.
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    _, height = letter
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, height - 50, "Alice Smith - Senior Backend Engineer - alice@example.com")
    c.setFont("Helvetica", 11)
    y = height - 90
    for line in [
        "Experience",
        "Acme Corp 2019-2022",
        "Built the widget pipeline",
        "Led a team of five engineers",
        "Globex Inc 2016-2019",
        "Shipped the billing platform",
        "LAST LEFT LINE HERE",
    ]:
        c.drawString(72, y, line)
        y -= 18
    y = height - 90
    for line in [
        "FIRST RIGHT LINE HERE",
        "Skills",
        "Python, Go, SQL",
        "Education",
        "MIT 2015-2019",
        "BSc Computer Science",
    ]:
        c.drawString(320, y, line)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


def _table_pdf() -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter)
    styles = getSampleStyleSheet()
    intro = Paragraph(
        "Jamie Doe, Senior Product Manager. Built and shipped three major product "
        "lines over six years, working closely with engineering and design partners.",
        styles["Normal"],
    )
    rows = [
        ["Employer", "Role", "Dates"],
        ["Acme Corp", "Senior Engineer", "2019-2022"],
        ["Globex Inc", "Engineer", "2016-2019"],
    ]
    table = Table(rows)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, (0, 0, 0))]))
    doc.build([intro, table])
    return buf.getvalue()


def test_a_single_column_pdf_extracts_its_text() -> None:
    text = extract_text("resume.pdf", _single_column_pdf())

    assert "onboarding redesign" in text
    assert "BA Economics, University of Somewhere, 2012-2016" in text


def test_a_two_column_pdf_extracts_the_left_column_before_the_right() -> None:
    """The regression that matters: column-blind extraction interleaves the
    two columns by y-coordinate instead of reading one all the way through.
    """
    text = extract_text("resume.pdf", _two_column_pdf())

    left_idx = text.find("LAST LEFT LINE HERE")
    right_idx = text.find("FIRST RIGHT LINE HERE")
    assert left_idx != -1
    assert right_idx != -1
    assert left_idx < right_idx


def test_a_tables_cell_text_appears_in_the_output() -> None:
    text = extract_text("resume.pdf", _table_pdf())

    assert "Acme Corp" in text
    assert "2019-2022" in text


def test_an_unsupported_extension_is_refused() -> None:
    with pytest.raises(ValidationError, match="cannot read"):
        extract_text("resume.pages", b"whatever content")


def test_a_near_empty_file_is_refused_with_paste_guidance() -> None:
    with pytest.raises(ValidationError, match="paste the text instead"):
        extract_text("resume.txt", b"Hi")


# --- the repair fallback ----------------------------------------------------
#
# No model is called. What is under test is the guarantee, not the prompt: a
# repair that invents a word must be thrown away, and the caller must be handed
# the original text rather than an error.

FUSED = (
    "DeepakKumarBackendEngineer\n"
    "Engineeredaproduction-graderealtimesystemservingliveusers\n"
    "Builtthepaymentsreconciliationjobthatclosesthebooksnightly\n"
    "StackPythonFastAPIPostgresRedisReactTypeScript\n"
) * 3


def _fake_repair(text: str) -> Any:
    """Stand in for generate_structured, returning whatever the test wants."""

    async def _call(_model_cls: Any, **kwargs: Any) -> tuple[Any, None]:
        return SimpleNamespace(text=text), None

    return _call


async def test_a_fused_extraction_is_respaced(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = FUSED.replace(
        "Engineeredaproduction-graderealtimesystemservingliveusers",
        "Engineered a production-grade realtime system serving live users",
    )
    monkeypatch.setattr(gateway, "generate_structured", _fake_repair(fixed))

    out = await repair_extraction(FUSED)

    assert "Engineered a production-grade realtime system" in out


async def test_an_invented_word_is_rejected_and_the_original_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole point. "Sonne" -> "Sonnet" adds one character, and one
    character is enough to put a sentence in a candidate's mouth.
    """
    invented = FUSED.replace("realtime", "real time production Sonnet")
    monkeypatch.setattr(gateway, "generate_structured", _fake_repair(invented))

    out = await repair_extraction(FUSED)

    assert out == FUSED
    assert "Sonnet" not in out


async def test_a_truncated_response_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "generate_structured", _fake_repair(FUSED[: len(FUSED) // 2]))

    out = await repair_extraction(FUSED)

    assert out == FUSED


async def test_a_model_failure_leaves_the_text_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(_model_cls: Any, **kwargs: Any) -> tuple[Any, None]:
        raise RuntimeError("provider is down")

    monkeypatch.setattr(gateway, "generate_structured", _boom)

    assert await repair_extraction(FUSED) == FUSED


async def test_an_oversized_document_is_never_sent_to_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _explode(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the repair agent must not be called for a long document")

    monkeypatch.setattr(gateway, "generate_structured", _explode)
    long_text = FUSED * 200
    assert len(long_text) > MAX_REPAIR_CHARS

    assert await repair_extraction(long_text) == long_text


async def test_text_that_parsed_cleanly_is_never_sent_to_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _explode(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a clean extraction must not cost a model call")

    monkeypatch.setattr(gateway, "generate_structured", _explode)

    text = await extract_text_with_repair("resume.pdf", _single_column_pdf())

    assert "onboarding redesign" in text
