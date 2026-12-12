"""The roles registry, and pulling it from the applicant tracking system.

A role used to be created fresh for every interview from a job description
pasted by hand, so the same opening existed once per candidate and the text was
retyped every time. Roles now live in their own registry: written or imported
once, picked from a list afterwards, and their parsed competency structure is
reused by every interview that references them.

A company publishes its openings through Ashby, which exposes a documented
public job-board endpoint. That is deliberately what this reads, rather than
scraping the careers page — the page renders its listings from this same API in
an iframe, so parsing the HTML would be reading a rendering of the thing we can
just ask for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from screening.core.config import settings
from screening.core.errors import ValidationError
from screening.core.logging import get_logger
from screening.db.models import Recruiter, Role

logger = get_logger(__name__)

_ASHBY_BOARD = "https://api.ashbyhq.com/posting-api/job-board/{board}"
# Catch-all "apply anyway" postings carry no real job description and would
# produce an interview with nothing to ask about.
_NOT_A_ROLE = re.compile(r"can'?t find a role|apply here|general application", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class Posting:
    external_id: str
    title: str
    department: str | None
    location: str | None
    description: str


async def fetch_postings(board: str | None = None) -> list[Posting]:
    """Currently open postings, as the ATS reports them."""
    url = _ASHBY_BOARD.format(board=board or settings.ashby_job_board)
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(url, params={"includeCompensation": "false"})
    if response.status_code != 200:
        logger.warning("ashby_fetch_failed", status=response.status_code)
        raise ValidationError(
            f"Could not reach the job board ({response.status_code}). "
            "Check the board name, or add the role by hand."
        )
    return postings_from(response.json())


def postings_from(payload: dict[str, Any]) -> list[Posting]:
    """Turn the board's JSON into postings worth interviewing for.

    Separate from the fetch so the filtering — which is where the judgement
    is — can be tested without an HTTP client.
    """
    postings: list[Posting] = []
    for job in payload.get("jobs", []):
        title = str(job.get("title") or "").strip()
        if not title or _NOT_A_ROLE.search(title):
            continue
        description = plain_text(str(job.get("descriptionHtml") or ""))
        if len(description) < 200:
            # Preparation needs a real description to build competencies from.
            logger.info("ashby_posting_skipped_thin", title=title[:80])
            continue
        postings.append(
            Posting(
                external_id=str(job.get("id") or f"ashby:{title}"),
                title=title,
                department=(str(job.get("department") or "") or None),
                location=(str(job.get("location") or "") or None),
                description=description,
            )
        )
    return postings


async def import_postings(
    db: AsyncSession, *, recruiter: Recruiter, postings: list[Posting]
) -> tuple[int, int]:
    """Upsert postings into the registry. Returns (added, updated).

    Matched on `external_id`, so running the import twice updates the same rows
    rather than filling the picker with duplicates of every opening.
    """
    added = updated = 0
    for posting in postings:
        role = (
            await db.execute(select(Role).where(Role.external_id == posting.external_id))
        ).scalar_one_or_none()

        if role is None:
            db.add(
                Role(
                    title=posting.title,
                    family="unclassified",
                    seniority="unclassified",
                    description_text=posting.description,
                    created_by_id=recruiter.id,
                    source="ashby",
                    external_id=posting.external_id,
                    department=posting.department,
                    location=posting.location,
                    is_open=True,
                    in_registry=True,
                )
            )
            added += 1
            continue

        # A re-import must not discard an edit made here, and must not throw
        # away a parsed role_spec unless the description actually changed —
        # re-parsing costs money and invalidates nothing otherwise.
        if role.description_text != posting.description:
            role.description_text = posting.description
            role.role_spec = None
        role.title = posting.title
        role.department = posting.department
        role.location = posting.location
        role.is_open = True
        role.in_registry = True
        updated += 1

    logger.info("ashby_import", added=added, updated=updated)
    return added, updated


def plain_text(html: str) -> str:
    """Ashby returns the description as HTML; preparation reads prose."""
    text = re.sub(r"<(br|/p|/li|/div|/h[1-6])[^>]*>", "\n", html, flags=re.IGNORECASE)
    text = _TAG.sub("", text)
    for entity, char in (
        ("&nbsp;", " "),
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&quot;", '"'),
        ("&#39;", "'"),
    ):
        text = text.replace(entity, char)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


__all__ = ["Posting", "fetch_postings", "import_postings", "plain_text", "postings_from"]
