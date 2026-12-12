"""Checkpoint round-tripping.

InterviewState holds a frozenset and two tuples, none of which survive JSON on
their own. A checkpoint that decodes into the wrong container types resumes an
interview that then re-asks questions it already asked — which looks to the
candidate like the interviewer forgetting the last ten minutes.
"""

from __future__ import annotations

from screening.domain.state_machine import EndReason, InterviewState, Phase
from screening.realtime.session import Clock
from screening.services.interviews.session_state import decode_state, encode_state


def _state() -> InterviewState:
    return InterviewState(
        blueprint_id="bp_test",
        phase=Phase.LISTENING,
        section_index=1,
        question_index=2,
        current_question_id="q3",
        current_section_id="sec_competency",
        follow_ups_asked_here=1,
        asked_follow_up_ids=frozenset({"fu_rollback", "fu_short"}),
        asked_question_ids=("q1", "q2", "q3"),
        shed_question_ids=("q9",),
        elapsed_ms=612_000,
        consent_granted=True,
        time_warning_given=True,
    )


def test_state_survives_a_round_trip_intact() -> None:
    restored = decode_state(encode_state(_state()))

    assert restored == _state()


def test_collection_fields_keep_their_types() -> None:
    """Equality alone would pass on a list; the machine needs the real types."""
    restored = decode_state(encode_state(_state()))

    assert isinstance(restored.asked_follow_up_ids, frozenset)
    assert isinstance(restored.asked_question_ids, tuple)
    assert isinstance(restored.shed_question_ids, tuple)
    # Frozen, so a resumed interview can be advanced with replace() as usual.
    assert restored.cursor.section_index == 1


def test_an_ended_state_keeps_its_reason() -> None:
    ended = InterviewState(
        blueprint_id="bp_test",
        phase=Phase.ENDED,
        end_reason=EndReason.CANDIDATE_LEFT,
    )

    assert decode_state(encode_state(ended)).end_reason is EndReason.CANDIDATE_LEFT


def test_a_resumed_clock_continues_from_where_it_stopped() -> None:
    """Without the offset the budgeter thinks a half-spent interview is fresh."""
    resumed = Clock(offset_ms=612_000)

    assert resumed.now_ms() >= 612_000
    assert Clock().now_ms() < 1_000
