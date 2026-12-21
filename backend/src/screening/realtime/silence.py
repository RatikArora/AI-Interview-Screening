"""Decides when the interviewer must break a silence.

The SDK's own away timer fires once per silence and never again, so a check-in
that failed (the model timed out, or its connection dropped and came back)
left the candidate in dead air until the hard timeout. This is polled instead,
counts only check-ins the candidate actually heard, and keeps retrying until
one is.
"""

from __future__ import annotations

from enum import StrEnum

CHECK_IN_AFTER_SECONDS = 20.0
RECOVER_AFTER_SECONDS = 3.0
RETRY_AFTER_SECONDS = 10.0
MAX_UNANSWERED_CHECK_INS = 3

# Tools are off for these turns, and without this the model read its intended
# tool call aloud ("Showing on screen: ...").
SPEAK_ONLY = " Just speak: no tools, and never mention the screen or any tool."

CHECK_IN_INSTRUCTIONS = (
    "The candidate has been quiet for a while. In one short, warm sentence, check "
    "in: tell them to take their time, or offer to repeat or rephrase the question. "
    "Do not move on to a new topic and do not answer the question for them." + SPEAK_ONLY
)
RECOVER_INSTRUCTIONS = (
    "Your connection dropped for a moment and the candidate may not have heard you. "
    "Apologise in a few words, then repeat your last question. If they were in the "
    "middle of answering, ask them to carry on from where they were." + SPEAK_ONLY
)


class Nudge(StrEnum):
    CHECK_IN = "check_in"
    RECOVER = "recover"


INSTRUCTIONS = {Nudge.CHECK_IN: CHECK_IN_INSTRUCTIONS, Nudge.RECOVER: RECOVER_INSTRUCTIONS}


class SilenceWatch:
    def __init__(
        self,
        now: float,
        *,
        check_in_after: float = CHECK_IN_AFTER_SECONDS,
        recover_after: float = RECOVER_AFTER_SECONDS,
        max_unanswered: int = MAX_UNANSWERED_CHECK_INS,
    ) -> None:
        self._check_in_after = check_in_after
        self._recover_after = recover_after
        self._max_unanswered = max_unanswered
        self._agent_speaking = False
        self._user_speaking = False
        self._quiet_since = now
        self._requested_at: float | None = None
        self._unanswered = 0
        self._unheard = 0
        self._recovering = False

    def agent_state(self, state: str, now: float) -> None:
        speaking = state == "speaking"
        if speaking and self._requested_at is not None:
            self._unanswered += 1
            self._requested_at = None
        if speaking:
            self._unheard = 0
        if speaking:
            self._recovering = False
        if self._agent_speaking and not speaking:
            self._quiet_since = now
        self._agent_speaking = speaking

    def user_state(self, state: str, now: float) -> None:
        speaking = state == "speaking"
        if speaking:
            self._unanswered = 0
            self._requested_at = None
        if self._user_speaking and not speaking:
            self._quiet_since = now
        self._user_speaking = speaking

    def model_failed(self, now: float) -> None:
        """The model errored or reconnected; whatever it was saying may be lost.

        A request already in flight keeps its timestamp, so a model failing on
        every call is retried at the retry pace, not once per error.
        """
        self._recovering = True
        self._quiet_since = min(self._quiet_since, now)

    def due(self, now: float) -> Nudge | None:
        if self._agent_speaking or self._user_speaking:
            return None
        if self._unanswered >= self._max_unanswered and not self._recovering:
            return None
        if self._unheard >= self._max_unanswered:
            # Asked repeatedly and never heard: the model is not answering.
            return None
        wait = self._recover_after if self._recovering else self._check_in_after
        if self._requested_at is not None:
            # A request already went out and was never heard: retry, not spam.
            wait = RETRY_AFTER_SECONDS
        since = self._requested_at if self._requested_at is not None else self._quiet_since
        if now - since < wait:
            return None
        if self._requested_at is not None:
            self._unheard += 1
        self._requested_at = now
        return Nudge.RECOVER if self._recovering else Nudge.CHECK_IN


__all__ = ["INSTRUCTIONS", "Nudge", "SilenceWatch"]
