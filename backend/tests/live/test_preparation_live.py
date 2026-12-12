"""End-to-end preparation against the real Anthropic API.

Marked ``live`` and excluded from the default suite because it costs money.
Run deliberately:

    make test-live

The fixtures are intentionally compact — this verifies the pipeline works and
that the questions are genuinely grounded, not that the model can read a
ten-page résumé.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from screening.schemas.blueprint import Priority
from screening.services.preparation import PreparationInput, prepare_interview

pytestmark = pytest.mark.live

RESUME = """
Priya Nair
Senior Backend Engineer — Bengaluru

Acme Payments — Senior Backend Engineer (Mar 2021 – Present)
- Led the migration of the billing service off a monolith to a separate service
  handling ~40,000 active subscriptions. Chose a dual-write cutover.
- Cut invoice generation p99 latency from 4.2s to 600ms by restructuring the
  aggregation queries and adding a materialised summary table.
- Introduced the on-call runbook process after a 3-hour outage in 2022.
- Mentors two junior engineers.

Zeta Logistics — Backend Engineer (Jul 2018 – Feb 2021)
- Built the shipment tracking API (Python, Django, PostgreSQL).
- Worked on a team that improved warehouse throughput significantly.

Skills: Python, Django, FastAPI, PostgreSQL, Redis, Kafka, AWS, Terraform
Education: B.E. Computer Science, RVCE, 2018
"""

JOB_DESCRIPTION = """
Senior Backend Engineer — Platform

You will own backend services that the rest of engineering builds on. This
means designing for other engineers as much as for end users.

What you'll do:
- Design and evolve core services handling significant transactional volume
- Own reliability: you will be on call for what you build, and you will be
  expected to improve what wakes you up
- Make and defend architectural decisions, including the ones that turn out
  to be wrong
- Raise the bar on code review and mentor engineers earlier in their career

We're looking for someone with real production ownership — not just shipping
features, but living with them. Strong PostgreSQL fundamentals matter here;
most of our hardest problems are data problems.
"""


async def test_preparation_produces_a_grounded_blueprint(tmp_path: Path) -> None:
    result = await prepare_interview(
        PreparationInput(
            interview_id="int_live_smoke",
            resume_text=RESUME,
            job_description=JOB_DESCRIPTION,
            role_title="Senior Backend Engineer — Platform",
            total_minutes=25,
        )
    )
    blueprint = result.blueprint

    # Save the artefact so a human can read what the model actually wrote.
    artefact = tmp_path / "blueprint.json"
    artefact.write_text(blueprint.model_dump_json(indent=2))
    print(f"\nblueprint written to {artefact}")
    print(f"cost: ${result.total_cost_usd:.4f}")

    # --- the parse understood the documents ---
    assert "priya" in result.profile.full_name.lower()
    assert result.profile.total_experience_years >= 5
    assert len(result.role_spec.competencies) >= 4

    # --- the interview fits and is well formed ---
    questions = [q for s in blueprint.sections for q in s.questions]
    assert len(questions) >= 5
    planned = sum(q.target_seconds for q in questions)
    assert planned <= 25 * 60
    assert blueprint.essential_question_count >= 1

    # --- the whole premise: it already knows who she is ---
    intro = blueprint.introduction.lower()
    assert "tell me about yourself" not in intro
    assert "priya" in intro

    # --- questions are grounded in her actual work, not generic ---
    grounded = [q for q in questions if q.grounding is not None]
    assert len(grounded) >= len(questions) // 2, "most questions should cite the résumé"

    corpus = " ".join(q.text.lower() for q in questions)
    assert any(
        term in corpus for term in ("billing", "invoice", "dual-write", "cutover", "shipment")
    ), "no question referenced anything specific from the résumé"

    # --- follow-ups are wired so they can actually fire mid-interview ---
    with_signals = [q for q in questions if q.expected_signals]
    assert len(with_signals) >= len(questions) // 2
    for question in questions:
        known = {s.id for s in question.expected_signals}
        for follow_up in question.follow_ups:
            if follow_up.trigger.signal_id:
                assert follow_up.trigger.signal_id in known

    print(json.dumps({"sections": len(blueprint.sections), "questions": len(questions)}))
    for section in blueprint.sections:
        print(f"\n[{section.kind}] {section.title}  ({section.target_seconds}s)")
        print(f"  transition: {section.transition_in}")
        for question in section.questions:
            marker = "*" if question.priority is Priority.ESSENTIAL else " "
            print(f"  {marker} ({question.target_seconds}s) {question.text}")
            for follow_up in question.follow_ups:
                print(f"        └─ [{follow_up.trigger.kind}] {follow_up.text}")
