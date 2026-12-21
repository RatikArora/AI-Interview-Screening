"""Which ended interviews get a report, and the transcript checkpoint round trip."""

from __future__ import annotations

from screening.domain.state_machine import EndReason
from screening.realtime.session import InterviewRecord
from screening.schemas.transcript import Speaker, TurnKind
from screening.services.interviews.loader import outcome_for
from screening.services.interviews.session_state import decode_record, encode_record
from screening.services.interviews.status import InterviewStatus


def _record(*, answered: bool) -> InterviewRecord:
    record = InterviewRecord(consent_granted=True)
    record.add_turn(Speaker.INTERVIEWER, TurnKind.QUESTION, "Ready?", start_ms=0, end_ms=1)
    if answered:
        record.add_turn(Speaker.CANDIDATE, TurnKind.ANSWER, "Yes, ready.", start_ms=2, end_ms=3)
    return record


def test_a_candidate_who_answered_then_left_still_gets_a_report() -> None:
    assert (
        outcome_for(EndReason.CANDIDATE_LEFT, _record(answered=True)) is InterviewStatus.COMPLETED
    )


def test_a_dropped_call_with_answers_still_gets_a_report() -> None:
    outcome = outcome_for(EndReason.TECHNICAL_FAILURE, _record(answered=True))
    assert outcome is InterviewStatus.COMPLETED


def test_leaving_before_any_answer_is_abandoned() -> None:
    outcome = outcome_for(EndReason.CANDIDATE_LEFT, _record(answered=False))
    assert outcome is InterviewStatus.ABANDONED


def test_declined_consent_is_always_abandoned() -> None:
    outcome = outcome_for(EndReason.CONSENT_DECLINED, _record(answered=True))
    assert outcome is InterviewStatus.ABANDONED


def test_transcript_checkpoint_round_trips() -> None:
    original = _record(answered=True)
    restored = decode_record(encode_record(original))
    assert [t.text for t in restored.turns] == ["Ready?", "Yes, ready."]
    assert restored.consent_granted is True
