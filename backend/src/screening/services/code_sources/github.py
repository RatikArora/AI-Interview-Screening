"""Finding code the candidate actually wrote recently.

The gates here exist because the failure mode is a gotcha. Most public GitHub
accounts are mostly tutorials, forks, and abandoned side projects, and being
asked to defend a decision in a four-year-old bootcamp repo is not an interview
question — it is an ambush. So a file only qualifies if all of these hold:

* the repository belongs to the candidate and is not a fork
* it was pushed within the last year
* the candidate personally authored commits to it within the last year
* the file is source code of a reasonable size, not config, lockfiles or vendored

If nothing qualifies, this returns nothing and preparation proceeds on résumé
and work experience alone. That path has to stay first-class: public code
correlates with spare time more than with ability, and a candidate without a
GitHub link must get an equally strong interview, not a thinner one.

Everything is best-effort. GitHub being slow, rate-limited or down delays no
interview and fails no preparation run.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx

from screening.core.config import settings
from screening.core.logging import get_logger
from screening.schemas.blueprint import CodeSnippet

logger = get_logger(__name__)

API = "https://api.github.com"

# Nothing older than this is worth asking about: people genuinely do not
# remember why they did something in a side project two years ago, and asking
# them to reconstruct it tests memory rather than judgement.
MAX_AGE = timedelta(days=365)

# Bounds on the whole operation. Preparation has a wall-clock budget and GitHub
# has a rate limit; neither is worth spending on a long tail of repositories.
MAX_REPOS_EXAMINED = 8
MAX_SNIPPETS = 4
# Five lines. The snippet exists to anchor a question and to be shown on screen
# whole, not to be studied — a candidate should take it in at a glance and spend
# the interview talking about the decision behind it rather than reading.
MAX_SNIPPET_LINES = 5
REQUEST_TIMEOUT = 12.0

# Extensions worth showing. Deliberately narrow: a question about someone's
# YAML is not a question about their engineering.
LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".c": "c",
    ".swift": "swift",
    ".scala": "scala",
    ".ex": "elixir",
    ".sql": "sql",
}

# Paths that are someone else's code, generated, or not worth a question.
EXCLUDED_PATH_PARTS = (
    "node_modules/",
    "vendor/",
    "dist/",
    "build/",
    "migrations/",
    ".min.",
    "test/",
    "tests/",
    "__tests__/",
    "spec/",
    "generated/",
    ".pb.",
    "_pb2",
)

# A file below this is a stub; above it, no one can read it inside an interview.
MIN_FILE_BYTES = 500
MAX_FILE_BYTES = 60_000

# Preferred anchor: something that *does* work. A five-line window starting at a
# function has a decision in it; one starting at a constant map is a lookup
# table, and "what pushed you towards this dictionary" is not a question anyone
# can answer. Observed on the first live fetch, which landed on exactly that.
_FUNCTION = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:def|function|func|fn)\s+\w+\s*\("
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?\("
    r"|^\s*(?:public|private|protected)\s+[\w<>\[\], ]+\s+\w+\s*\("
)
# Acceptable anchor when the file has no function near the top.
_DECLARATION = re.compile(
    r"^\s*(?:async\s+)?(?:def|class|func|fn|function|public|private|protected|"
    r"export|const|let|var|type|interface|struct|impl|module)\b"
)
# A declaration that only opens a literal: data, not behaviour.
_LITERAL_ASSIGNMENT = re.compile(r"=\s*[{\[(]\s*$")
# Lines that are never the interesting part of a file.
_PREAMBLE = re.compile(r"^\s*(?:import|from|#|//|/\*|\*|package|use|using|require)\b")


def username_from(github_url: str) -> str | None:
    """Pull the account name out of whatever the recruiter pasted."""
    raw = github_url.strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    # Exact host, not a substring: "github.com.example.net" contains
    # "github.com" and would otherwise have its first path segment read as a
    # GitHub account. Nothing is fetched from the pasted host — every call goes
    # to the hardcoded API base — so this only ever mined the wrong username,
    # but a host check that matches the wrong hosts is not worth keeping.
    host = parsed.netloc.lower().rsplit("@", 1)[-1].split(":")[0]
    if host != "github.com" and not host.endswith(".github.com"):
        return None
    parts = [segment for segment in parsed.path.split("/") if segment]
    return parts[0] if parts else None


def _headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    # Optional: only public repositories are read, so a token buys rate limit
    # (5,000/hour instead of 60) rather than access.
    token = settings.github_token.get_secret_value()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _is_interesting(path: str, size: int) -> bool:
    lowered = path.lower()
    if any(part in lowered for part in EXCLUDED_PATH_PARTS):
        return False
    if not any(lowered.endswith(suffix) for suffix in LANGUAGE_BY_SUFFIX):
        return False
    return MIN_FILE_BYTES <= size <= MAX_FILE_BYTES


def _language_of(path: str) -> str:
    for suffix, language in LANGUAGE_BY_SUFFIX.items():
        if path.lower().endswith(suffix):
            return language
    return "text"


def _window(content: str) -> tuple[str, int]:
    """Take the first coherent five lines. Returns ``(text, start_line)``.

    Anchored on behaviour, falling back to any declaration, falling back to the
    first line of substance. At five lines the anchor decides everything: a
    function gives you a signature and its opening logic — something a person
    looks at and remembers deciding — while the top of the file gives you
    imports and a constant map, which nobody can be asked a question about.
    """
    lines = content.splitlines()
    start = _first_match(lines, lambda line: bool(_FUNCTION.match(line)))
    if start is None:
        start = _first_match(
            lines,
            lambda line: bool(_DECLARATION.match(line)) and not _LITERAL_ASSIGNMENT.search(line),
        )
    if start is None:
        start = _first_match(
            lines[:60], lambda line: bool(line.strip()) and not _PREAMBLE.match(line)
        )
    start = start or 0
    return "\n".join(lines[start : start + MAX_SNIPPET_LINES]), start + 1


def _first_match(lines: list[str], matches: Callable[[str], bool]) -> int | None:
    return next((i for i, line in enumerate(lines) if matches(line)), None)


async def fetch_recent_code(github_url: str) -> list[CodeSnippet]:
    """Return up to a handful of snippets the candidate recently wrote.

    Never raises. An empty list means "ask about their experience instead",
    which is a perfectly good interview.
    """
    username = username_from(github_url)
    if not username:
        logger.info("github_url_unusable", url=github_url[:120])
        return []

    cutoff = datetime.now(UTC) - MAX_AGE
    try:
        async with httpx.AsyncClient(
            base_url=API, headers=_headers(), timeout=REQUEST_TIMEOUT
        ) as client:
            repos = await _recent_owned_repos(client, username, cutoff)
            snippets: list[CodeSnippet] = []
            for repo in repos:
                if len(snippets) >= MAX_SNIPPETS:
                    break
                snippet = await _snippet_from(client, username, repo, cutoff)
                if snippet is not None:
                    snippets.append(snippet)
    except Exception as exc:
        logger.warning("github_fetch_failed", username=username, error=str(exc))
        return []

    logger.info("github_code_collected", username=username, snippets=len(snippets))
    return snippets


async def _recent_owned_repos(
    client: httpx.AsyncClient, username: str, cutoff: datetime
) -> list[dict[str, Any]]:
    response = await client.get(
        f"/users/{username}/repos",
        params={"sort": "pushed", "direction": "desc", "per_page": 30, "type": "owner"},
    )
    if response.status_code in (401, 403):
        # Loud, because the failure is otherwise invisible: an expired token
        # silently drops us to 60 requests an hour and snippets just stop
        # appearing, with nothing in the logs pointing at the cause.
        logger.error(
            "github_auth_rejected",
            status=response.status_code,
            token_configured=bool(settings.github_token.get_secret_value()),
            remaining=response.headers.get("x-ratelimit-remaining"),
            hint="GITHUB_TOKEN is missing, expired or revoked; code snippets are disabled",
        )
        return []
    if response.status_code != 200:
        logger.warning("github_repos_unavailable", status=response.status_code)
        return []

    repos: list[dict[str, Any]] = []
    for repo in response.json():
        if repo.get("fork") or repo.get("archived") or repo.get("private"):
            continue
        pushed = repo.get("pushed_at")
        if not pushed or datetime.fromisoformat(pushed.replace("Z", "+00:00")) < cutoff:
            # Sorted by pushed descending, so everything after this is older too.
            break
        repos.append(repo)
        if len(repos) >= MAX_REPOS_EXAMINED:
            break
    return repos


async def _recent_commit_by(
    client: httpx.AsyncClient, username: str, full_name: str, cutoff: datetime
) -> dict[str, Any] | None:
    """The candidate's most recent commit to a repository they own.

    ``?author=<login>`` is the strongest attribution GitHub offers, and it is
    tried first. But it only matches when the commit's email is verified on the
    account, and committing from a laptop whose git is configured with a work
    address or ``user@hostname.local`` is extremely common — GitHub then reports
    ``author: null`` and the filter silently returns nothing.

    That is not a candidate without code; it is a candidate with a normal git
    config, and it made code questions impossible for most people. So when the
    strict filter finds nothing, an unattributed commit is accepted in a
    repository the candidate owns and did not fork. A collaborator committing
    under an unlinked email into someone else's personal repo is rare; a
    misconfigured local git is not.
    """
    strict = await client.get(
        f"/repos/{full_name}/commits",
        params={"author": username, "since": cutoff.isoformat(), "per_page": 5},
    )
    if strict.status_code == 200 and strict.json():
        return dict(strict.json()[0])

    loose = await client.get(
        f"/repos/{full_name}/commits",
        params={"since": cutoff.isoformat(), "per_page": 10},
    )
    if loose.status_code != 200 or not loose.json():
        return None

    for commit in loose.json():
        author = commit.get("author") or {}
        # Somebody else's linked account: definitely not the candidate.
        if author.get("login") and author["login"].lower() != username.lower():
            continue
        if author.get("login"):
            return dict(commit)
        logger.info(
            "github_commit_unlinked_email_accepted",
            repository=full_name,
            email=commit.get("commit", {}).get("author", {}).get("email", "")[:80],
        )
        return dict(commit)
    return None


async def _snippet_from(
    client: httpx.AsyncClient, username: str, repo: dict[str, Any], cutoff: datetime
) -> CodeSnippet | None:
    """One snippet from one repository, or None if it does not qualify."""
    full_name = repo["full_name"]

    head = await _recent_commit_by(client, username, full_name, cutoff)
    if head is None:
        return None
    detail = await client.get(f"/repos/{full_name}/commits/{head['sha']}")
    if detail.status_code != 200:
        return None

    # The largest source file they touched in that commit: the one they spent
    # the most thought on, and the one they are most likely to remember.
    candidates = [
        f
        for f in detail.json().get("files", [])
        if _is_interesting(f.get("filename", ""), f.get("changes", 0) * 40 + MIN_FILE_BYTES)
    ]
    if not candidates:
        return None
    target = max(candidates, key=lambda f: f.get("changes", 0))
    path = target["filename"]

    blob = await client.get(f"/repos/{full_name}/contents/{path}", params={"ref": head["sha"]})
    if blob.status_code != 200:
        return None
    payload = blob.json()
    if payload.get("encoding") != "base64" or payload.get("size", 0) > MAX_FILE_BYTES:
        return None

    try:
        content = base64.b64decode(payload["content"]).decode("utf-8")
    except ValueError, UnicodeDecodeError:
        return None

    text, start_line = _window(content)
    if not text.strip():
        return None

    committed = head.get("commit", {}).get("author", {}).get("date")
    return CodeSnippet(
        language=_language_of(path),
        repository=full_name,
        path=path,
        url=f"https://github.com/{full_name}/blob/{head['sha']}/{path}#L{start_line}",
        start_line=start_line,
        authored_at=committed[:10] if committed else None,
        content=text,
    )


__all__ = ["MAX_AGE", "MAX_SNIPPETS", "fetch_recent_code", "username_from"]
