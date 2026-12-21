"""The roles registry, and pulling it from the public jobs board.

A role used to be created fresh for every interview from a job description
pasted by hand, so the same opening existed once per candidate and the text was
retyped every time. Roles now live in their own registry: written or imported
once, picked from a list afterwards, and their parsed competency structure is
reused by every interview that references them.

Openings are imported from otavo.ai/jobs. The listing page links to one page
per job, and each job page carries a schema.org `JobPosting` block in
`application/ld+json` — the structured data published for search engines. That
block is what this reads, rather than the rendered HTML, because it is a
documented format with named fields and does not move when the page is
restyled.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from screening.core.config import settings
from screening.core.errors import ValidationError
from screening.core.logging import get_logger
from screening.db.models import Recruiter, Role

logger = get_logger(__name__)

SOURCE = "otavo"
# Catch-all "apply anyway" postings carry no real job description and would
# produce an interview with nothing to ask about.
_NOT_A_ROLE = re.compile(r"can'?t find a role|apply here|general application", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_JOB_PATH = re.compile(r"/jobs/([a-z0-9]{16,64})\b")
_LD_JSON = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE
)
# Polite to the site, and quick enough: ~40 pages in a few seconds.
_CONCURRENCY = 5


@dataclass(frozen=True, slots=True)
class Posting:
    external_id: str
    title: str
    department: str | None
    location: str | None
    description: str


async def fetch_postings(board_url: str | None = None) -> list[Posting]:
    """Currently open postings, as the jobs board lists them."""
    listing_url = board_url or settings.jobs_board_url
    headers = {"User-Agent": "screening-role-import/1.0"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, headers=headers) as client:
        listing = await client.get(listing_url)
        if listing.status_code != 200:
            logger.warning("jobs_board_fetch_failed", status=listing.status_code)
            raise ValidationError(
                f"Could not reach the jobs board ({listing.status_code}). "
                "Check JOBS_BOARD_URL, or add the role by hand."
            )

        gate = asyncio.Semaphore(_CONCURRENCY)

        async def one(job_id: str) -> Posting | None:
            async with gate:
                page = await client.get(urljoin(listing_url, f"/jobs/{job_id}"))
            if page.status_code != 200:
                logger.warning("job_page_fetch_failed", job_id=job_id, status=page.status_code)
                return None
            return posting_from_page(page.text, job_id=job_id)

        results = await asyncio.gather(*(one(i) for i in job_ids(listing.text)))
    return [p for p in results if p is not None]


def job_ids(listing_html: str) -> list[str]:
    """Job ids linked from the listing page, first-seen order, no repeats."""
    return list(dict.fromkeys(_JOB_PATH.findall(listing_html)))


def posting_from_page(html: str, *, job_id: str) -> Posting | None:
    """The page's JobPosting, or None if it is not one worth interviewing for.

    Separate from the fetch so the filtering — which is where the judgement
    is — can be tested without an HTTP client.
    """
    job = _job_posting(html)
    if job is None:
        logger.info("job_page_without_posting", job_id=job_id)
        return None
    title = str(job.get("title") or "").strip()
    if not title or _NOT_A_ROLE.search(title):
        return None
    description = plain_text(str(job.get("description") or ""))
    if len(description) < 200:
        # Preparation needs a real description to build competencies from.
        logger.info("job_posting_skipped_thin", title=title[:80])
        return None
    return Posting(
        external_id=f"{SOURCE}:{job_id}",
        title=title,
        department=(str(job.get("occupationalCategory") or "").strip() or None),
        location=_location(job.get("jobLocation")),
        description=description,
    )


def _job_posting(html: str) -> dict[str, Any] | None:
    for block in _LD_JSON.findall(html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def _location(value: Any) -> str | None:
    """schema.org allows one Place or a list; each holds a PostalAddress."""
    places = value if isinstance(value, list) else [value]
    names: list[str] = []
    for place in places:
        address = place.get("address") if isinstance(place, dict) else None
        if not isinstance(address, dict):
            continue
        parts = [
            str(address.get(k) or "").strip()
            for k in ("addressLocality", "addressRegion", "addressCountry")
        ]
        name = ", ".join(p for p in parts if p)
        if name and name not in names:
            names.append(name)
    return " / ".join(names) or None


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
                    source=SOURCE,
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

    logger.info("roles_import", added=added, updated=updated)
    return added, updated


def plain_text(html: str) -> str:
    """Descriptions may carry HTML; preparation reads prose."""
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


__all__ = [
    "SOURCE",
    "Posting",
    "fetch_postings",
    "import_postings",
    "job_ids",
    "plain_text",
    "posting_from_page",
]
