"""The deterministic half of résumé parsing: every link, without a model.

There are two parsers, and they are not redundant. This one finds URLs — it
reads PDF link annotations, DOCX relationships and the visible text, and it
cannot invent a repository that does not exist. The agent parser
(``extract_profile``) reads meaning, and is the only one that can tell a
portfolio from a conference talk. Running both means the URL is never a guess
and the judgement is never a regex.

This exists because the text parser alone was losing everything. On a real
candidate's CV — already in the system, already interviewed — ``extract_text``
returned zero URLs while the file carried eight link annotations: their GitHub
profile, three project repositories, their LinkedIn and their company. Modern
résumés hyperlink a word or an icon rather than printing the address, so the
URL lives only in the annotation and never appears in the text at all. The
candidate got no code questions and nobody could see why.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field

from screening.core.logging import get_logger

logger = get_logger(__name__)

# Matches a bare host/path too ("github.com/foo"), because CVs print addresses
# without a scheme constantly. Trailing punctuation is stripped afterwards:
# "see github.com/foo." must not capture the full stop.
_URL = re.compile(
    r"""(?:https?://|www\.)[^\s<>"'\)\]}]+"""
    r"""|(?<![@\w.])[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:com|dev|io|org|net|in|me|ai|co|app|xyz|tech|sh|page)"""
    r"""(?:/[^\s<>"'\)\]}]*)?""",
    re.IGNORECASE,
)
# Escaped rather than literal: the curly quotes and em dash are characters ruff
# flags as ambiguous, and they are here precisely because CVs are full of them.
_TRAILING = ".,;:!?-'\"()[]}" + "\u2014\u2019\u201d\u00bb"

_GITHUB_HOSTS = ("github.com", "gitlab.com", "bitbucket.org")
_LINKEDIN_HOSTS = ("linkedin.com",)
# Hosts that are someone's work rather than someone's homepage. Kept apart from
# `portfolio` because a recruiter reads them differently.
_PROFILE_HOSTS = (
    "behance.net",
    "dribbble.com",
    "medium.com",
    "dev.to",
    "stackoverflow.com",
    "kaggle.com",
    "scholar.google.com",
    "notion.site",
    "substack.com",
    "figma.com",
    "youtube.com",
    "speakerdeck.com",
)
# Never useful to an interviewer, and one of them is a template placeholder that
# ships on half the CVs on the internet.
_NOISE = ("example.com", "lorem", "w3.org", "schemas.openxmlformats.org", "adobe.com")


@dataclass(slots=True)
class HarvestedLinks:
    """Every URL found in a document, sorted into what it is."""

    github: list[str] = field(default_factory=list)
    linkedin: list[str] = field(default_factory=list)
    profiles: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)

    @property
    def all(self) -> list[str]:
        return [*self.github, *self.linkedin, *self.profiles, *self.other]

    def __bool__(self) -> bool:
        return bool(self.all)


def harvest(filename: str, data: bytes, text: str) -> HarvestedLinks:
    """Every link in the document, from wherever it is hiding.

    Annotations first: a hyperlinked word carries its address nowhere else.
    """
    found: list[str] = []
    lowered = filename.lower()
    if lowered.endswith(".pdf"):
        found += _from_pdf_annotations(data)
    elif lowered.endswith(".docx"):
        found += _from_docx_relationships(data)
    found += _from_text(text)
    return _sort_out(found)


def as_text_block(links: HarvestedLinks) -> str:
    """The links as a block to append to the résumé text.

    Appended rather than returned separately so every downstream reader — the
    profile agent, the question writers, the recruiter looking at the extracted
    text — sees the same document. A link the agent cannot see may as well not
    have been found.
    """
    if not links:
        return ""
    lines = ["", "LINKS FOUND IN THIS DOCUMENT"]
    lines += [f"- {url}" for url in links.all]
    return "\n".join(lines)


def _from_pdf_annotations(data: bytes) -> list[str]:
    try:
        import pdfplumber

        urls: list[str] = []
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages:
                for link in page.hyperlinks or ():
                    urls.append(_decode(link.get("uri")))
                for annot in page.annots or ():
                    action = (annot.get("data") or {}).get("A")
                    if isinstance(action, dict):
                        urls.append(_decode(action.get("URI")))
        return [u for u in urls if u]
    except Exception as exc:
        logger.warning("pdf_annotation_read_failed", error=str(exc)[:200])
        return []


def _from_docx_relationships(data: bytes) -> list[str]:
    """DOCX keeps hyperlink targets in the relationship parts, not the text."""
    try:
        urls: list[str] = []
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if not name.endswith(".rels"):
                    continue
                body = archive.read(name).decode("utf-8", errors="replace")
                urls += re.findall(r'Target="(https?://[^"]+)"', body)
        return urls
    except Exception as exc:
        logger.warning("docx_relationship_read_failed", error=str(exc)[:200])
        return []


def _from_text(text: str) -> list[str]:
    """URLs printed in the visible text.

    A schemeless match must be entirely lowercase to count. Without that rule
    the bare-host pattern happily reads "B.Tech" and "Socket.io" as addresses —
    a qualification and a library — because `.tech` and `.io` are real TLDs.
    People type domains in lowercase and capitalise product names, and that
    distinction turns out to separate the two cleanly.
    """
    urls: list[str] = []
    for match in _URL.finditer(text):
        found = match.group(0)
        schemeless = not found.lower().startswith(("http://", "https://", "www."))
        if schemeless and found != found.lower():
            continue
        urls.append(found)
    return urls


def _decode(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _normalise(url: str) -> str:
    url = url.strip().rstrip(_TRAILING)
    if url.lower().startswith(("http://", "https://", "mailto:")):
        return url
    return f"https://{url}"


def _sort_out(urls: list[str]) -> HarvestedLinks:
    links = HarvestedLinks()
    seen: set[str] = set()
    for raw in urls:
        if not raw or raw.lower().startswith("mailto:"):
            continue
        url = _normalise(raw)
        key = url.rstrip("/").lower()
        if key in seen:
            continue
        host = key.split("//", 1)[-1].split("/", 1)[0]
        if any(noise in key for noise in _NOISE):
            continue
        seen.add(key)
        if any(h in host for h in _GITHUB_HOSTS):
            links.github.append(url)
        elif any(h in host for h in _LINKEDIN_HOSTS):
            links.linkedin.append(url)
        elif any(h in host for h in _PROFILE_HOSTS):
            links.profiles.append(url)
        else:
            links.other.append(url)
    return links


__all__ = ["HarvestedLinks", "as_text_block", "harvest"]
