"""The difficulty dial, as it reaches preparation and the live interviewer."""

from __future__ import annotations

from screening.api.routers.recruiter import CreateInterviewRequest
from screening.schemas.interview_brief import Difficulty, render_interview_brief


def test_easy_asks_for_simple_questions_and_read_only_code() -> None:
    brief = render_interview_brief(Difficulty.EASY, None, None)
    assert brief is not None
    assert "easy" in brief.lower()
    assert "what does this code do" in brief


def test_standard_adds_nothing() -> None:
    assert render_interview_brief(Difficulty.STANDARD, None, None) is None


def test_a_stored_string_resolves() -> None:
    assert render_interview_brief("easy", None, None) == render_interview_brief(
        Difficulty.EASY, None, None
    )


def test_an_unknown_level_falls_back_to_the_baseline_not_an_error() -> None:
    assert render_interview_brief("impossible", None, None) is None


def test_the_recruiters_note_still_comes_last() -> None:
    brief = render_interview_brief(Difficulty.EASY, ["Python"], "Ask about Celery.")
    assert brief is not None
    assert brief.endswith("Ask about Celery.")
    assert brief.index("easy") < brief.index("Python")


def test_new_interviews_default_to_easy() -> None:
    request = CreateInterviewRequest(
        candidate_name="A",
        candidate_email="a@example.com",
        resume_text="x" * 400,
        role_title="Engineer",
        job_description="y" * 400,
    )
    assert request.difficulty is Difficulty.EASY
