"""The deterministic link parser.

Its whole job is that a candidate never loses a repository because their CV
hyperlinked the word "GitHub" instead of printing the address. A real résumé in
this system carried eight links and produced none.
"""

from __future__ import annotations

import io
import zipfile

from screening.services.links import as_text_block, harvest


def _docx_with(targets: list[str]) -> bytes:
    """The smallest DOCX shape that carries hyperlink relationships."""
    rels = "".join(
        f'<Relationship Id="r{i}" Target="{t}" TargetMode="External"/>'
        for i, t in enumerate(targets)
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/_rels/document.xml.rels",
            f'<?xml version="1.0"?><Relationships>{rels}</Relationships>',
        )
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


def test_a_github_url_in_plain_text_is_found() -> None:
    links = harvest("cv.txt", b"", "Code at https://github.com/priya/billing")
    assert links.github == ["https://github.com/priya/billing"]


def test_a_bare_host_without_a_scheme_is_found() -> None:
    """CVs print "github.com/priya" constantly."""
    links = harvest("cv.txt", b"", "github.com/priya")
    assert links.github == ["https://github.com/priya"]


def test_a_qualification_is_not_a_url() -> None:
    """`.tech` and `.io` are real TLDs; B.Tech and Socket.io are not links.

    Both were harvested from a real résumé before the lowercase rule.
    """
    links = harvest("cv.txt", b"", "B.Tech in CS. Built with Socket.io and Node.js")
    assert links.all == []


def test_trailing_punctuation_is_not_part_of_the_url() -> None:
    links = harvest("cv.txt", b"", "See https://github.com/priya/api, then call me.")
    assert links.github == ["https://github.com/priya/api"]


def test_links_are_sorted_by_what_they_are() -> None:
    text = (
        "https://github.com/priya https://www.linkedin.com/in/priya "
        "https://dribbble.com/priya https://priya.dev"
    )
    links = harvest("cv.txt", b"", text)
    assert links.github and links.linkedin and links.profiles
    assert links.other == ["https://priya.dev"]


def test_the_same_link_twice_is_recorded_once() -> None:
    text = "https://github.com/priya and again https://github.com/priya/"
    assert harvest("cv.txt", b"", text).github == ["https://github.com/priya"]


def test_template_placeholders_are_dropped() -> None:
    """Half the CV templates on the internet ship example.com."""
    assert harvest("cv.txt", b"", "https://www.example.com/me").all == []


def test_an_email_address_is_not_a_link() -> None:
    links = harvest("cv.txt", b"", "reach me at priya@ventory.in or mailto:priya@ventory.in")
    assert links.all == []


def test_docx_hyperlink_targets_are_read_from_the_relationships() -> None:
    """Word keeps the address out of the text, exactly like a PDF annotation."""
    data = _docx_with(["https://github.com/priya/app", "https://www.linkedin.com/in/priya"])
    links = harvest("cv.docx", data, "GitHub | LinkedIn")
    assert links.github == ["https://github.com/priya/app"]
    assert links.linkedin == ["https://www.linkedin.com/in/priya"]


def test_a_document_with_no_links_produces_no_block() -> None:
    assert as_text_block(harvest("cv.txt", b"", "No links here.")) == ""


def test_the_block_lists_every_link_it_found() -> None:
    block = as_text_block(harvest("cv.txt", b"", "https://github.com/priya"))
    assert "LINKS FOUND IN THIS DOCUMENT" in block
    assert "https://github.com/priya" in block


def test_unreadable_bytes_never_break_the_upload() -> None:
    """A corrupt PDF must still yield its text; links are a bonus, not a gate."""
    assert harvest("cv.pdf", b"not a pdf at all", "https://github.com/priya").github
