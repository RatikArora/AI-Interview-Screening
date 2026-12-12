"""The console list depends on two derivations that must never guess wrong: what a
résumé summarises to, and what a status reads as. Both are pure, so they are tested
without a database or an HTTP client.
"""

from __future__ import annotations

from screening.api.routers.recruiter import _coverage_from, _profile_meta_line, _stage_label
from screening.schemas.common import SeniorityLevel
from screening.schemas.profile import CandidateProfile, Experience, Project, Skill
from screening.services.interviews.status import InterviewStatus

FULL_PROFILE = CandidateProfile(
    full_name="Priya Nair",
    total_experience_years=6.4,
    inferred_seniority=SeniorityLevel.SENIOR,
    experiences=[
        Experience(
            organisation="Acme",
            title="Backend Engineer",
            start="2018-01",
            end="2021-02",
            summary="Owned the billing service.",
        ),
        Experience(
            organisation="Razorpay",
            title="Senior Backend Engineer",
            start="2021-03",
            end=None,
            summary="Leads the payments platform team.",
        ),
    ],
    skills=[
        Skill(name="Go"),
        Skill(name="Postgres"),
        Skill(name="Kafka"),
        Skill(name="Redis"),
    ],
)


class TestProfileMetaLine:
    def test_full_profile_leads_with_the_current_employer(self) -> None:
        # Razorpay has no end date, so it outranks Acme even though Acme is listed
        # first in the experiences list.
        assert _profile_meta_line(FULL_PROFILE) == "Razorpay · 6 yrs · Go, Postgres, Kafka"

    def test_no_experiences_drops_the_employer_segment(self) -> None:
        profile = FULL_PROFILE.model_copy(
            update={
                "experiences": [],
                "projects": [Project(name="Side project", description="A thing built alone.")],
            }
        )

        assert _profile_meta_line(profile) == "6 yrs · Go, Postgres, Kafka"

    def test_no_profile_falls_back_to_not_parsed_yet(self) -> None:
        assert _profile_meta_line(None) == "Résumé not parsed yet"

    def test_no_skills_drops_the_skills_segment(self) -> None:
        profile = FULL_PROFILE.model_copy(update={"skills": []})

        assert _profile_meta_line(profile) == "Razorpay · 6 yrs"


class TestStageLabel:
    def test_every_status_maps_to_a_label(self) -> None:
        expected = {
            InterviewStatus.DRAFT: "Parsing résumé",
            InterviewStatus.PREPARING: "Parsing résumé",
            InterviewStatus.READY: "Blueprint ready",
            InterviewStatus.IN_PROGRESS: "Interviewing",
            # Not "Interviewed": analysis is queued the moment the transcript
            # commits, so this status always has a job in flight.
            InterviewStatus.COMPLETED: "Analysing",
            InterviewStatus.ANALYSED: "Report ready",
            InterviewStatus.FAILED: "Preparation failed",
            InterviewStatus.EXPIRED: "Link expired",
            InterviewStatus.ABANDONED: "Not completed",
        }

        for status in InterviewStatus:
            assert _stage_label(status) == expected[status]

    def test_a_failed_analysis_is_not_reported_as_still_running(self) -> None:
        """The whole point of the flag: COMPLETED means two different things."""
        assert _stage_label(InterviewStatus.COMPLETED, analysis_failed=True) == "Analysis failed"

    def test_the_failed_flag_only_speaks_for_the_status_that_owns_it(self) -> None:
        """A failed analysis cannot relabel a stage it says nothing about.

        Guards the obvious way to write this wrong — checking the flag before
        the status, which would report a preparation failure, an expired link
        and a completed report all as "Analysis failed".
        """
        for status in InterviewStatus:
            if status is InterviewStatus.COMPLETED:
                continue
            assert _stage_label(status, analysis_failed=True) == _stage_label(status)


class TestCoverage:
    """Coverage describes how much of the interview happened, never how good
    the candidate was — see the ranking prohibition in schemas.report.
    """

    def test_no_report_yet_reads_as_absent_rather_than_zero(self) -> None:
        assert _coverage_from(0, 0, 0) is None

    def test_a_fully_covered_interview(self) -> None:
        coverage = _coverage_from(6, 6, 3)
        assert coverage is not None
        assert coverage.completeness == 1.0
        assert coverage.substantiation == 0.5

    def test_a_half_finished_interview_is_not_a_weak_candidate(self) -> None:
        coverage = _coverage_from(8, 4, 4)
        assert coverage is not None
        # Half the plan went unexamined, and everything examined landed firmly.
        assert coverage.completeness == 0.5
        assert coverage.substantiation == 1.0

    def test_nothing_assessed_leaves_substantiation_unknown(self) -> None:
        """Zero here would read as "no strong evidence found", which is a claim
        about the candidate. Nothing was examined, so nothing is known.
        """
        coverage = _coverage_from(7, 0, 0)
        assert coverage is not None
        assert coverage.completeness == 0.0
        assert coverage.substantiation is None
