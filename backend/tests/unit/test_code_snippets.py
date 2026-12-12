"""Code attached to questions, and the time it costs to read.

Two guarantees here. A model can reference a snippet but never supply one, so
code shown to a candidate as their own is always code they actually wrote. And
a question carrying code gets reading time, because the silence watchdog starts
the moment the interviewer stops talking — which is the moment reading starts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import httpx

from screening.core.config import settings
from screening.domain.time_budget import (
    MAX_READING_SECONDS,
    SECONDS_PER_SNIPPET_LINE,
    silence_allowance_seconds,
)
from screening.schemas.blueprint import CodeSnippet, SectionKind
from screening.schemas.common import RoleFamily, SeniorityLevel
from screening.schemas.drafts import BlueprintDraft, Depth, DraftQuestion, DraftSection
from screening.services.code_sources.github import _recent_commit_by, _window, username_from
from screening.services.preparation.compiler import compile_blueprint
from tests.factories import make_question

FIVE_LINES = (
    "def refresh_summary(subscription_id):\n"
    "    with advisory_lock(subscription_id):\n"
    "        rows = fetch_invoice_lines(subscription_id)\n"
    "        summary.upsert(subscription_id, total=sum(r.amount for r in rows))\n"
    "        return summary"
)


_CUTOFF = datetime.now(UTC) - timedelta(days=365)


def _snippet(snippet_id: str = "snip_abc") -> CodeSnippet:
    return CodeSnippet(
        id=snippet_id,
        language="python",
        repository="priya/billing-tools",
        path="billing/summary.py",
        url="https://github.com/priya/billing-tools/blob/abc123/billing/summary.py#L12",
        start_line=12,
        authored_at="2026-04-02",
        content=FIVE_LINES,
    )


def _draft(snippet_id: str | None) -> BlueprintDraft:
    return BlueprintDraft(
        introduction=(
            "Hi Priya, thanks for making the time. I read through the billing work "
            "at Acme and wanted to dig into the decisions behind it."
        ),
        interviewer_persona=(
            "You are a warm, experienced technical interviewer. One question at a "
            "time, and you let silence do its work."
        ),
        closing="That's everything from me. The team will be in touch within a week.",
        sections=[
            DraftSection(
                kind=SectionKind.EXPERIENCE_DEEP_DIVE,
                title="Billing migration",
                transition_in="Let's start with the billing work.",
                questions=[
                    DraftQuestion(
                        text="What pushed you towards taking a lock there rather than a queue?",
                        intent="Establish the reasoning behind a concurrency decision.",
                        competency_ids=["system_design"],
                        depth=Depth.DEEP,
                        snippet_id=snippet_id,
                    )
                ],
            ),
            DraftSection(
                kind=SectionKind.COMPETENCY_PROBE,
                title="Reliability",
                transition_in="Let's talk about running this in production.",
                questions=[
                    DraftQuestion(
                        text="Walk me through what woke you up most often on this service.",
                        intent="Establish production ownership.",
                        competency_ids=["system_design"],
                    )
                ],
            ),
        ],
    )


def _compile(draft: BlueprintDraft, snippets: list[CodeSnippet] | None):  # type: ignore[no-untyped-def]
    return compile_blueprint(
        draft,
        interview_id="int_test",
        candidate_name="Priya Nair",
        role_title="Senior Backend Engineer",
        role_family=RoleFamily.ENGINEERING,
        target_seniority=SeniorityLevel.SENIOR,
        total_minutes=25,
        snippets=snippets,
    )


# --- substitution -----------------------------------------------------------


def test_a_referenced_snippet_is_substituted_verbatim() -> None:
    blueprint = _compile(_draft("snip_abc"), [_snippet()])
    question = blueprint.sections[0].questions[0]

    assert question.snippet is not None
    # Verbatim: the code a candidate is shown must be the code they wrote.
    assert question.snippet.content == FIVE_LINES
    assert question.snippet.repository == "priya/billing-tools"


def test_a_snippet_id_the_writer_invented_is_dropped_not_faked() -> None:
    """The question survives — it was written to stand on its own when heard."""
    blueprint = _compile(_draft("snip_never_supplied"), [_snippet()])
    question = blueprint.sections[0].questions[0]

    assert question.snippet is None
    assert question.text.startswith("What pushed you")


def test_questions_without_a_snippet_are_unaffected() -> None:
    blueprint = _compile(_draft(None), [_snippet()])

    assert all(q.snippet is None for s in blueprint.sections for q in s.questions)


def test_no_snippets_available_still_compiles() -> None:
    """The no-GitHub path has to stay first-class, not degraded."""
    blueprint = _compile(_draft("snip_abc"), None)

    assert blueprint.sections[0].questions[0].snippet is None


# --- reading time -----------------------------------------------------------


def test_a_question_without_code_keeps_the_plain_allowance() -> None:
    plain = make_question(qid="q1")

    assert silence_allowance_seconds(plain, settings.silence_timeout_seconds) == (
        settings.silence_timeout_seconds
    )


def test_a_question_with_code_buys_reading_time() -> None:
    with_code = make_question(qid="q1")
    with_code.snippet = _snippet()

    allowance = silence_allowance_seconds(with_code, settings.silence_timeout_seconds)

    assert allowance == settings.silence_timeout_seconds + 5 * SECONDS_PER_SNIPPET_LINE
    # The whole point: a candidate reading code is not nudged mid-file.
    assert allowance > settings.silence_timeout_seconds


def test_reading_time_is_capped() -> None:
    huge = make_question(qid="q1")
    huge.snippet = _snippet().model_copy(update={"content": "x = 1\n" * 400})

    allowance = silence_allowance_seconds(huge, settings.silence_timeout_seconds)

    assert allowance == settings.silence_timeout_seconds + MAX_READING_SECONDS


def test_a_missing_question_falls_back_to_the_base_allowance() -> None:
    assert silence_allowance_seconds(None, 12.0) == 12.0


# --- snippet selection ------------------------------------------------------


def test_the_window_starts_at_a_declaration_not_at_the_imports() -> None:
    """Five arbitrary lines are usually imports; five useful ones start at a def."""
    source = (
        "import os\n"
        "from billing import summary\n"
        "\n"
        "\n"
        "def refresh_summary(subscription_id):\n"
        "    with advisory_lock(subscription_id):\n"
        "        return summary\n"
    )

    text, start_line = _window(source)

    assert text.startswith("def refresh_summary")
    assert start_line == 5
    assert len(text.splitlines()) <= 5


def test_the_window_skips_a_constant_map_in_favour_of_a_function() -> None:
    """The first live fetch landed on a lookup table.

    "What pushed you towards this dictionary" is not a question anyone can
    answer, so behaviour wins over data when both are present.
    """
    source = (
        "import x\n"
        "\n"
        "const messages = {\n"
        "\tA: 'a',\n"
        "\tB: 'b',\n"
        "};\n"
        "\n"
        "function normalise(value) {\n"
        "\treturn value.trim();\n"
        "}\n"
    )

    text, start_line = _window(source)

    assert text.startswith("function normalise")
    assert start_line == 8


def test_a_file_with_only_data_still_yields_something() -> None:
    """Better a constant than nothing; the writer can decline to use it."""
    text, start_line = _window("import a\n\nSETTINGS = {\n 'k': 'v',\n}\n")

    assert text.startswith("SETTINGS")
    assert start_line == 3


def test_username_is_pulled_from_whatever_was_pasted() -> None:
    assert username_from("https://github.com/priyanair") == "priyanair"
    assert username_from("github.com/priyanair/") == "priyanair"
    assert username_from("https://github.com/priyanair/some-repo") == "priyanair"
    assert username_from("https://gitlab.com/priyanair") is None
    assert username_from("") is None


def test_a_host_that_merely_contains_github_com_is_not_github() -> None:
    """The check was a substring test, so any domain could carry the string and
    have its first path segment read as an account name.
    """
    assert username_from("https://github.com.attacker.example/victim") is None
    assert username_from("https://notgithub.com/victim") is None
    assert username_from("https://github.com.evil.net/victim") is None
    # Credentials and a port do not change which host was named.
    assert username_from("https://someone@github.com:443/priyanair") == "priyanair"


# --- attribution ------------------------------------------------------------
#
# GitHub can only link a commit to an account when the commit's email is
# verified on it. Committing from a laptop with a work address, or with the
# default `user@hostname.local`, leaves `author: null` — and the strict author
# filter then finds nothing. A real candidate's account produced zero snippets
# from eight qualifying repositories for exactly this reason.


class _FakeCommitsClient:
    """Stands in for the GitHub commits endpoints."""

    def __init__(self, strict: list[dict[str, Any]], loose: list[dict[str, Any]]) -> None:
        self._strict = strict
        self._loose = loose
        self.calls: list[dict[str, Any]] = []

    async def get(self, _path: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        self.calls.append(params)
        body = self._strict if "author" in params else self._loose
        return SimpleNamespace(status_code=200, json=lambda: body)


def _commit(sha: str, login: str | None, email: str) -> dict[str, Any]:
    return {
        "sha": sha,
        "author": {"login": login} if login else None,
        "commit": {"author": {"email": email, "date": "2026-03-30T00:00:00Z"}},
    }


async def test_a_linked_commit_is_used_directly() -> None:
    client = _FakeCommitsClient(
        strict=[_commit("aaa", "ratik", "ratik@example.com")],
        loose=[],
    )

    head = await _recent_commit_by(cast(httpx.AsyncClient, client), "ratik", "ratik/repo", _CUTOFF)

    assert head is not None
    assert head["sha"] == "aaa"


async def test_an_unlinked_commit_in_their_own_repo_is_accepted() -> None:
    client = _FakeCommitsClient(
        strict=[],
        loose=[_commit("bbb", None, "ratikarora@Ratiks-MacBook-Air.local")],
    )

    head = await _recent_commit_by(cast(httpx.AsyncClient, client), "ratik", "ratik/repo", _CUTOFF)

    assert head is not None
    assert head["sha"] == "bbb"


async def test_somebody_elses_linked_commit_is_never_accepted() -> None:
    """The guarantee the loose path must not break: never ask someone about
    code another identifiable person wrote.
    """
    client = _FakeCommitsClient(
        strict=[],
        loose=[_commit("ccc", "someone-else", "other@example.com")],
    )

    assert (
        await _recent_commit_by(cast(httpx.AsyncClient, client), "ratik", "ratik/repo", _CUTOFF)
        is None
    )
