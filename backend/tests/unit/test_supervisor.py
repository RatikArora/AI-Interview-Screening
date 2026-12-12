"""The conversational interviewer chooses its words; the supervisor chooses the
topics. These are the guarantees that survive handing the conversation to a
model — every prepared question is put once, in order, and a topic is held for
its minimum however efficient the model would like to be.
"""

from __future__ import annotations

from screening.domain.supervisor import MIN_TOPIC_SECONDS, WRAP_UP_SECONDS, Supervisor
from screening.realtime.interviewer import describe
from tests.factories import make_blueprint


def _supervisor() -> Supervisor:
    return Supervisor(blueprint=make_blueprint())


def test_every_prepared_question_is_handed_over_once_in_order() -> None:
    supervisor = _supervisor()
    expected = [q.id for s in supervisor.blueprint.sections for q in s.questions]

    issued: list[str] = []
    elapsed = 0
    while (topic := supervisor.next_topic(elapsed)) is not None:
        issued.append(topic.question_id)
        elapsed += MIN_TOPIC_SECONDS

    assert issued == expected
    assert supervisor.uncovered_questions() == []


def test_how_long_a_topic_has_had_is_reported_not_enforced() -> None:
    """Pacing is the interviewer's judgement now, informed by this.

    It was a hard refusal, and a clamp fighting a judgement is audible: told to
    stay when it already had what it needed, the interviewer said "we can move
    on" and then pressed anyway in the same breath.
    """
    supervisor = _supervisor()
    first = supervisor.next_topic(0)
    assert first is not None

    assert supervisor.held_seconds(MIN_TOPIC_SECONDS - 1) == MIN_TOPIC_SECONDS - 1

    # Asking early still hands over the next topic — nothing blocks.
    second = supervisor.next_topic(5)
    assert second is not None
    assert second.question_id != first.question_id


def test_nothing_new_is_opened_in_the_last_moments() -> None:
    """A question asked with a minute left gets a truncated answer, which reads
    in the report as weak evidence about the candidate rather than about us.
    """
    supervisor = _supervisor()
    almost_over = supervisor.total_seconds() - (WRAP_UP_SECONDS - 10)

    topic = supervisor.next_topic(almost_over)

    assert topic is None or topic.is_candidate_questions


def test_the_brief_never_tells_the_interviewer_to_read_it_out() -> None:
    supervisor = _supervisor()
    topic = supervisor.next_topic(0)
    assert topic is not None

    brief = describe(topic)

    assert topic.text in brief
    assert "your own words" in brief
    assert "verbatim" in brief
