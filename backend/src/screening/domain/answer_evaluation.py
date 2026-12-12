"""Mechanical assessment of a candidate answer, used only to pick follow-ups.

This runs inside the live interview loop, so it must be fast and deterministic:
no model calls, no I/O, no network. It answers exactly one question — "is there
a prepared follow-up worth asking right now?" — and nothing else.

It deliberately does **not** judge answer quality. Quality assessment belongs to
the post-interview pipeline, which has a real model and no one waiting. Treating
these coarse heuristics as scoring signal would be both unfair and unsupportable
in a hiring context.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from screening.schemas.blueprint import FollowUp, Question, TriggerKind

# Phrases indicating the candidate does not have the answer. Matching is done on
# word-boundary regexes so "not sure" does not fire inside "not surely".
_UNCERTAINTY_PATTERNS = tuple(
    re.compile(rf"\b{p}\b")
    for p in (
        r"i don'?t (?:really )?know",
        r"i'?m not (?:really |entirely |totally )?sure",
        r"i (?:can'?t|cannot) (?:quite )?remember",
        r"i don'?t recall",
        r"no idea",
        r"i'?ve never (?:done|used|worked with)",
        r"not familiar with",
        r"that'?s outside (?:my|what i)",
    )
)

_FIRST_PERSON_SINGULAR = re.compile(r"\b(?:i|i'?m|i'?ve|i'?d|i'?ll|my|mine|myself)\b")
_FIRST_PERSON_PLURAL = re.compile(r"\b(?:we|we'?re|we'?ve|our|ours|us|the team)\b")

# Markers that an answer contains concrete detail rather than generalities.
_NUMBER = re.compile(r"\b\d")
_SPECIFICITY_MARKERS = re.compile(
    r"\b(?:because|so that|instead of|rather than|trade-?off|we chose|i chose|"
    r"the reason|which meant|led to|resulted in|for example|specifically)\b"
)


def normalise(text: str) -> str:
    """Lowercase and collapse whitespace/punctuation for keyword matching."""
    return re.sub(r"\s+", " ", text.lower()).strip()


@dataclass(frozen=True, slots=True)
class AnswerAssessment:
    """Everything the state machine needs to decide what to say next."""

    word_count: int
    covered_signal_ids: frozenset[str]
    missing_signal_ids: frozenset[str]
    expressed_uncertainty: bool
    has_personal_ownership: bool
    has_specifics: bool

    @property
    def is_substantive(self) -> bool:
        return self.word_count >= 25 and not self.expressed_uncertainty


def assess_answer(question: Question, answer_text: str) -> AnswerAssessment:
    """Evaluate one answer against the signals its question was designed to elicit."""
    text = normalise(answer_text)
    words = text.split()
    word_count = len(words)

    covered: set[str] = set()
    missing: set[str] = set()
    for signal in question.expected_signals:
        if any(normalise(keyword) in text for keyword in signal.keywords):
            covered.add(signal.id)
        else:
            missing.add(signal.id)

    singular = len(_FIRST_PERSON_SINGULAR.findall(text))
    plural = len(_FIRST_PERSON_PLURAL.findall(text))

    return AnswerAssessment(
        word_count=word_count,
        covered_signal_ids=frozenset(covered),
        missing_signal_ids=frozenset(missing),
        expressed_uncertainty=any(p.search(text) for p in _UNCERTAINTY_PATTERNS),
        # Credit ownership when the candidate speaks in the first person at all,
        # or when they simply never framed the work as collective.
        has_personal_ownership=singular > 0 or plural == 0,
        has_specifics=bool(_NUMBER.search(text)) or bool(_SPECIFICITY_MARKERS.search(text)),
    )


def _trigger_fires(follow_up: FollowUp, assessment: AnswerAssessment) -> bool:
    trigger = follow_up.trigger
    match trigger.kind:
        case TriggerKind.ALWAYS:
            return True
        case TriggerKind.MISSING_SIGNAL:
            return trigger.signal_id in assessment.missing_signal_ids
        case TriggerKind.TOO_SHORT:
            return assessment.word_count < (trigger.min_words or 0)
        case TriggerKind.NO_PERSONAL_OWNERSHIP:
            return not assessment.has_personal_ownership
        case TriggerKind.NO_SPECIFICS:
            return not assessment.has_specifics
        case TriggerKind.EXPRESSED_UNCERTAINTY:
            return assessment.expressed_uncertainty


def select_follow_up(
    question: Question,
    assessment: AnswerAssessment,
    already_asked: frozenset[str],
) -> FollowUp | None:
    """Pick the highest-priority prepared follow-up whose trigger fires.

    Returns None when the answer needs no follow-up, when every matching
    follow-up has already been used, or when the question's follow-up budget is
    exhausted — all of which mean "move on".
    """
    if assessment.expressed_uncertainty:
        # Pressing someone who has already said they don't know is the fastest
        # way to make an interview feel hostile. Only an explicitly
        # uncertainty-targeted follow-up (a gentler reframe) is allowed.
        candidates = [
            f
            for f in question.follow_ups
            if f.id not in already_asked and f.trigger.kind is TriggerKind.EXPRESSED_UNCERTAINTY
        ]
    else:
        candidates = [
            f
            for f in question.follow_ups
            if f.id not in already_asked and _trigger_fires(f, assessment)
        ]

    if not candidates:
        return None
    return min(candidates, key=lambda f: (f.order, f.id))


__all__ = [
    "AnswerAssessment",
    "assess_answer",
    "normalise",
    "select_follow_up",
]
