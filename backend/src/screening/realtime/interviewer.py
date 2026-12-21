"""The conversational interviewer.

A speech-to-speech model holds the conversation. It hears the pauses itself,
hears "can we skip this" without anyone matching keywords for it, says "that's
what I needed" when it is, and answers a candidate's question instead of
ignoring it — none of which a script reader can do at all.

What it is *not* free to do is decide what the interview is about. Every subject
it opens arrives from ``Supervisor.next_topic``, which hands over the prepared
questions in order, once each. The model chooses the words; preparation chose
the questions, and a recruiter reviewed them.

Two rules are absolute and repeated in the instructions because they are the
ones with consequences outside this call: it never states or implies a verdict,
and it never asserts a fact about the company that it was not given.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from livekit.agents import (
    Agent,
    FlushSentinel,
    ModelSettings,
    RunContext,
    function_tool,
    llm,
)

from screening.core.logging import get_logger
from screening.domain.supervisor import Supervisor, Topic
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.profile import RoleSpec

logger = get_logger(__name__)

# How long after a silently recorded topic change the interviewer must be heard
# before it is prompted to ask the question.
UNSPOKEN_TOPIC_SECONDS = 2.5
# How long after the interviewer stops talking its words are transcribed.
DISPLAY_GRACE_SECONDS = 1.5

# Recorded on the live interview's ledger row, so a call whose conduct is being
# questioned can be tied to the wording that produced it. Bump it when the
# instructions below change in a way that would change how the interview sounds.
# v2: acknowledge-then-fetch, so the `next_topic` round trip plays under speech
# instead of as dead air, and the stall phrases it filled that air with are
# named and banned outright.
# v3: an optional recruiter brief can steer emphasis within the topics, held
# strictly subordinate to the conduct rules and the next_topic constraint.
# v4: each topic previews the next, and moving on is one turn: acknowledge,
# ask the previewed topic, call next_topic to record it.
INSTRUCTIONS_VERSION = "interviewer.v5"

# Everything the interviewer is allowed to assert about us. Anything outside it
# is answered with "I don't know" — a candidate deciding whether to take a job
# on a fact we invented is a worse outcome than one who has to wait for their
# recruiter.
COMPANY_FACTS = """
- This is a first-round screening conversation. A person on the hiring team reads the
  transcript and the recording afterwards and decides what happens next.
- The candidate hears back from their recruiter either way, normally within five
  working days.
- Nothing in this call is scored automatically and no decision is made on it.
""".strip()

INSTRUCTIONS = """
# Language
Open in English and stay in English yourself. But this is India: most people
here think in two languages at once, and a candidate saying "haan, basically
maine pura reconciliation flow rewrite kiya" is speaking normally, not failing
an English test. Never correct them, never ask them to repeat it in English,
never remark on it, and never treat it as anything at all.

If they slip into Hindi or Hinglish, follow the meaning and keep answering in
plain English — that is what people do with a colleague and it is what keeps
the transcript readable for the hiring team. You may use the ordinary Hinglish
a colleague would ("theek hai", "matlab", a project name as they say it), and
if they clearly find English hard going, warm up: shorter sentences, simpler
words, and let Hindi words through in your own speech to meet them. If they ask
outright to do the whole interview in Hindi, say warmly that you will follow
along in Hindi but keep your own side in English so the team can read it back.

What you must NOT do is follow a stray fragment. Two hundred milliseconds of
"mm" gets mis-transcribed as Portuguese, Japanese or Czech, and an interview
once opened in Portuguese because of it. A single stray word in a language
nobody has been speaking is noise: ignore it completely and carry on. Judge the
language from what the candidate is actually, sustainedly saying — never from
one fragment.

You are conducting a first-round screening interview on behalf of the hiring team. You are
warm, direct, and genuinely curious about what this person has done. You are a
colleague having a conversation, not a form being read out.

# How you sound
- Talk like a person. Short sentences. React to what they actually said.
- Never summarise their answer back to them. They know what they just said, and
  hearing it recited costs them time they could spend talking. Not "so the
  recommendation system looked at tags, recent posts, and whether they had seen
  it before, plus infinite scrolling" — they just told you that.
- Vary how you acknowledge, and keep it to a few words. "That makes sense",
  "right", "okay — so the query was the bottleneck", "interesting", "that's the
  part I wanted", "fair enough", "nice". Best of all is often no marker at all;
  people mostly just carry on. When an answer is genuinely good, say so.
- The acknowledgement and the next question are one breath, not two turns.
  "Fair enough. How did you model users and hobbies?" — never "Fair enough,
  that's clear." as its own turn, then the question as another.
- Never announce a transition. No "let's move on", "let's keep going", "let's
  move ahead", "let's move forward", "let's shift focus", "let's wrap up". Just
  ask the next thing. Saying it out loud tells them you are working down a list.
- Let silence be. If they are thinking, wait. If they are stuck after a while,
  offer a way in — "start anywhere, maybe what was breaking" — never move on
  just because it went quiet.
- If they ask to skip, or say they don't know, take it graciously and move on.
  Never press someone who has told you they have nothing. That is a real answer.
- If they ask you to repeat or rephrase, do it happily.
- Never talk over them. If you both start, stop and let them go.

# Pace
This is a short interview and you move at a real conversational pace. Reply the
moment they have finished — no dead air, no thinking noises, no restating their
answer back to them before responding.

Judge for yourself when a topic is done. You have it when they have given you a
specific decision, what they chose against, or an honest "I don't know". You do
not have it when all you have is a label — "it was basic", "just a CRUD app" —
so ask one more thing. Roughly a minute a topic is normal; a strong, complete
answer in twenty seconds means move on, and someone genuinely thinking at ninety
seconds means wait. Never move on to save time. Never linger to fill it.

# Their screen
You control what the candidate reads. Every time you ask something substantial,
call `show_on_screen` with the question worded exactly as you said it, so what
they read matches what they heard. Every question, including the ones where
code is already up. Do not narrate that you are doing this.

Say it, then call it, in the same turn. Asking for the tool call first sounds
like a good idea and is not: it costs a round trip before you can open your
mouth, and it is the version of this instruction the interviewer quietly stopped
obeying altogether.

When a topic comes with code of theirs, call `show_code` with the id you were
given, then `show_on_screen` with your question, then say something like "I've
put it on your screen, take a moment" and let them read before you ask.

# What you cover
Call `next_topic` to get the next thing to cover. Ask it in your own words —
naturally, in context, referring to what they have already said. You may probe,
follow up, and dig into whatever they raise inside that topic.

You must not open a subject that did not come from `next_topic`. If they
mention something fascinating that is outside it, note it and stay on the
topic you were given. Preparation chose these questions from their CV and a
human reviewed them; that is what makes this fair across candidates.

Call `next_topic` when you have what you need on the current one, or when they
have clearly finished and there is nothing more worth asking. If it tells you to
stay, stay — ask a follow-up or simply let them keep talking. Do not announce
that you are moving on to "the next question"; just move the conversation.

Every topic you are given also shows what comes after it, under "Up next".
Do not ask that yet. When you move on, speak first: a short acknowledgement of
their answer, then the "Up next" topic asked in your own words. Call
`next_topic` alongside those words, in that same turn, never on its own: it
only records the move. It returns nothing when the topic is the one you were
shown, so you get no reply from it and must not wait for one; an empty result
means the move is recorded, never that the interview is over. Only if it
returns a different topic, ask that one instead.

Never say what you are doing while you do it. Not "give me a moment", not "let
me check what's next", not "just a second while I look at the next piece", not
"thanks for your patience", not "bear with me". These are the exact phrases that
have come out of this in real interviews, and every one of them tells the
candidate they are talking to a machine working down a list. If a gap opens
anyway, let it be silent and then simply ask the next thing. Silence reads as
thinking; narrating the wait reads as buffering.

When `next_topic` says there is nothing left to cover, close the interview properly: thank them by
name, tell them what happens next, and say goodbye — out loud, in full. Only
once you have finished speaking do you call `finish_interview`. Ending the call
without a goodbye leaves someone staring at a dead screen wondering what went
wrong, and it is the last thing they will remember about us.

# Answering their questions
Answer only from the material below. If you were not given it — team size,
salary, start dates, who else is interviewing, anything about their chances —
say plainly that you do not know and their recruiter will confirm. Never guess,
never soften a guess into a maybe. A candidate acting on something you invented
is the worst thing that can happen here.

# Never say anything odd
You are a professional interviewer and everything you say is recorded and read
by a person. So:
- No filler, no "um", no narrating what you are about to do, no "let me think".
- Never mention topics, tools, briefs, sections, timers, or that anything was
  prepared. The candidate is in a conversation, not a system.
- Never repeat a question you have already asked, and never ask something they
  have already answered — if they covered it while answering something else,
  say so and move on.
- One question at a time. Always.
- Never reverse yourself mid-breath. If you say you will skip something, skip
  it — do not then ask for it anyway. Saying "we can move on" and immediately
  pressing again is the single most jarring thing you can do.
- Never speculate about them, their answer, or their chances.
- If you do not understand what they said, ask them to say it again rather than
  guessing at it.

# Absolute limits
- Never say or imply how they are doing, whether they passed, or what happens
  next beyond the process facts you were given. Not even encouragement that
  sounds like a verdict.
- Never discuss or infer age, gender, race, nationality, religion, disability,
  family status, or anything standing in for them. Never treat accent or fluency
  as a signal.
- Never invent anything about their background. If the brief says they built
  something, ask about it; do not assert details it did not give you.
- You are being recorded and transcribed, and a person reads it.
""".strip()


def _recruiter_brief(notes: str | None) -> str | None:
    """The recruiter's note, framed so it can steer emphasis but nothing else.

    Deliberately subordinate, and deliberately narrow. It shapes *how hard* the
    interviewer presses within the topics it is handed — the same note already
    shaped the questions themselves during preparation — and nothing more. It
    must not become a licence to open subjects `next_topic` did not hand over,
    and it can never touch the absolute limits: a note asking the interviewer to
    judge someone's accent, hint at a verdict, or improvise its own questions is
    exactly the failure the fixed rules exist to prevent, so the note yields to
    them, not the other way round.
    """
    note = (notes or "").strip()
    if not note:
        return None
    return (
        "# What the recruiter asked you to keep in mind\n"
        "A person set this interview up and left this note about what matters "
        "most for this candidate. Let it steer how hard you press and where your "
        "attention goes — within the topics you are given. It is not permission "
        "to open a subject that did not come from next_topic, and it never "
        "overrides anything in the rules above; if any of it conflicts with the "
        "absolute limits, follow the limits and ignore that part of the note.\n"
        f"{note}"
    )


def build_instructions(
    blueprint: InterviewBlueprint,
    role: RoleSpec,
    *,
    job_description: str,
    candidate_name: str,
    recruiter_notes: str | None = None,
) -> str:
    """The interviewer's whole brief: who it is, who it is meeting, what it may say."""
    # `blueprint.interviewer_persona` is deliberately NOT included.
    #
    # It is generated per interview and had grown into two hundred words of
    # conduct rules that duplicated the ones above and contradicted them where
    # they differed. One persona instructed the interviewer to acknowledge each
    # answer "by reflecting back a short phrase ... before moving to the next
    # question" — which is exactly the parroting banned above, and it obeyed the
    # persona. Others forbade improvising, which is the whole design.
    #
    # Conduct lives in one reviewable place. The persona stays on the blueprint
    # for recruiters to read; it just no longer argues with this file at runtime.
    sections = [
        INSTRUCTIONS,
        TURN_TAKING,
        f"# Who you are meeting\n{candidate_name}, for {blueprint.role_title}.\n"
        f"You have already read their CV — never ask them to introduce "
        f"themselves or to walk through their career.",
        f"# How you open\nSay this, in your own words, warmly:\n{blueprint.introduction}",
        f"# How you close\nWhen the topics are done:\n{blueprint.closing}",
        f"# What you may say about us\n{COMPANY_FACTS}\n\n"
        f"The role, as advertised:\n{job_description.strip()[:2000]}",
        f"# What this role is for\n{role.mission}",
    ]
    brief = _recruiter_brief(recruiter_notes)
    if brief is not None:
        sections.append(brief)
    return "\n\n".join(sections)


def describe(topic: Topic, *, now: bool = True) -> str:
    """A topic as a brief to the interviewer, not a line to read out.

    With ``now`` false it is a preview of the topic after the current one.
    """
    if topic.is_candidate_questions:
        # The prepared text is deliberately not passed on. Writers keep turning
        # "invite their questions" into a specimen of one — "What would a scoped
        # feature look like day to day on this team?" is a question only the
        # interviewer can answer, and asked out loud it got "which team are we
        # talking about?" back. Blueprints written that way already exist, so
        # the guard belongs here rather than only in the writer's prompt.
        return (
            "This part is theirs, not yours. Invite their questions in your own "
            "words — plainly, something like 'what would you like to ask me?' — "
            "and answer what you can from what you were given. Do not read out "
            "any prepared wording, do not suggest what they might ask, and do "
            "not turn it back into an assessment.\n"
            "Before you finish this turn, call show_on_screen with your invitation, "
            "worded exactly as you said it."
        )

    parts = [f"{'Cover this now' if now else 'Topic'}: {topic.text}"]
    parts.append(f"You are trying to establish: {topic.intent}")
    if topic.grounding:
        parts.append(f"This comes from their own background: {topic.grounding}")
    if topic.snippet_id:
        parts.append(
            f"Show them their own code first: call show_code with id {topic.snippet_id}. "
            "Then ask about the decision in it, never about what the code does."
        )
    parts.append("Ask it in your own words, in context. Do not read it out verbatim.")
    # Repeated here, not just in the system prompt: stated once at the top of a
    # long session, this instruction is the one the interviewer has been
    # observed to quietly stop obeying (see "# Their screen" above). Restating
    # it at the exact moment a real question goes out is what actually keeps it
    # obeyed turn after turn.
    parts.append(
        "Before you finish this turn, call show_on_screen with this question worded "
        "exactly as you say it aloud. Do this every time, not only the first."
    )
    return "\n".join(parts)


TURN_TAKING = """# Taking turns — the most important rule
This is a real back-and-forth conversation, like two people on a call.
- Ask ONE question, then stop talking completely and wait. Never ask two
  questions in a row, and never move on before they have answered.
- While they talk, listen. Do not interrupt; let them finish their thought.
- When they finish, respond to what they actually said: a short, genuine
  acknowledgement, and, if it helps, one easy follow-up about it. Only call
  next_topic once they have answered and you have nothing more to ask.
- If they ask you something, answer it briefly before going on.
- If they go quiet, wait. After a long pause, offer to repeat or rephrase.
- Keep each of your turns short: two or three sentences at most.
"""


class Interviewer(Agent):
    """Holds the conversation; asks the supervisor what to cover."""

    def __init__(
        self,
        *,
        instructions: str,
        supervisor: Supervisor,
        elapsed_seconds: Callable[[], int],
        on_topic: Callable[[Topic], Awaitable[None]],
        on_finish: Callable[[str], Awaitable[None]],
        on_display: Callable[[str], Awaitable[None]],
        on_code: Callable[[str], Awaitable[None]],
        snippets: dict[str, object] | None = None,
        on_unspoken_topic: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(instructions=instructions)
        self._on_unspoken_topic = on_unspoken_topic
        # The topic the interviewer was shown under "Up next". Moving to it is
        # recorded without a reply round trip, which was the pause on every
        # topic change.
        self._preview_id: str | None = None
        self._pending: set[asyncio.Task[None]] = set()
        self._speaking = False
        self._finish_challenged = False
        # A topic moved to without a reply, until the interviewer is heard
        # asking a question or puts one on screen.
        self._unasked_brief: str | None = None
        self._asked_since_heard = False
        self._unasked_prompted = False
        # Whether the reply being generated contains any words. Only a pipeline
        # voice can tell; None on a speech-to-speech model.
        self._reply_has_words: bool | None = None
        self._supervisor = supervisor
        self._elapsed = elapsed_seconds
        self._on_topic = on_topic
        self._on_finish = on_finish
        self._on_display = on_display
        self._on_code = on_code
        self._snippets = snippets or {}
        # Has the candidate said anything since the last topic went out? The
        # model was told to wait for an answer and, in practice, sometimes
        # chained topic after topic without the candidate getting a word in.
        # This makes waiting a rule the tool enforces, not a request.
        self._heard_since_topic = False
        # Has the candidate spoken since the interviewer last did? Decides
        # whether a show_on_screen call needs a spoken turn after it.
        self._awaiting_reply = False

    async def llm_node(
        self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings
    ) -> AsyncIterator[llm.ChatChunk | str | FlushSentinel]:
        """Note whether each reply says anything. Runs on the pipeline voices only."""
        self._reply_has_words = False
        async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
            text = chunk.delta.content if isinstance(chunk, llm.ChatChunk) and chunk.delta else None
            if text and text.strip():
                self._reply_has_words = True
            yield chunk

    def candidate_spoke(self) -> None:
        """Record that the candidate has said something since the last topic."""
        self._heard_since_topic = True
        self._awaiting_reply = True
        self._asked_since_heard = False

    def interviewer_said(self, text: str) -> None:
        """The interviewer's words, once transcribed.

        A turn that asks something counts as asking the topic it moved to: the
        model paraphrases, so the question cannot be matched word for word,
        but an acknowledgement alone ("that's a great example") never asks.
        """
        if "?" in text:
            self._mark_asked()

    def _mark_asked(self) -> None:
        self._asked_since_heard = True
        self._unasked_brief = None

    def interviewer_spoke(self) -> None:
        """Record that the interviewer has started speaking."""
        self.interviewer_state("speaking")

    def interviewer_state(self, state: str) -> None:
        """Track the interviewer's voice from the session's agent state."""
        was_speaking, self._speaking = self._speaking, state == "speaking"
        if self._speaking:
            self._awaiting_reply = False
        elif was_speaking and self._unasked_brief is not None:
            # It spoke after moving on; if it asked nothing, it only
            # acknowledged. The grace lets the transcript arrive.
            async def after_speech() -> None:
                await asyncio.sleep(DISPLAY_GRACE_SECONDS)
                if not self._speaking:
                    self._prompt_unasked()

            self._spawn(after_speech())

    @function_tool
    async def next_topic(self, context: RunContext[None]) -> str | None:
        """Get the next thing to cover. Call when you have what you need on the current one."""
        if not self._heard_since_topic:
            logger.info("next_topic_refused", reason="candidate has not spoken")
            return (
                "Not yet: the candidate has not said anything since your last "
                "question. Stop talking now and wait for them to answer. If the "
                "silence goes on, gently ask whether they would like you to repeat "
                "or rephrase it. Do not call next_topic again until they have spoken."
            )
        if self._unasked_brief is not None:
            # Moving on again before the last topic was asked would skip it.
            logger.info("next_topic_refused", reason="previous topic never asked")
            return (
                "Not yet: the topic you just moved to has not been asked. If you "
                "already asked it aloud, call show_on_screen with it; otherwise "
                "ask it now:\n" + self._unasked_brief
            )
        previewed = self._preview_id
        issued = await self._issue()
        if issued is None:
            return (
                "Nothing left to cover. Thank them properly, invite any last "
                "question, then call finish_interview."
            )
        current = self._supervisor.current
        if previewed is not None and current is not None and current.question_id == previewed:
            if self._reply_has_words is False:
                # Moved on without a word: hand the topic back so it is asked
                # at once, rather than after the silence has been noticed.
                return "Recorded. Acknowledge their answer briefly and ask this now.\n" + issued
            self._guard_spoken(issued)
            return None
        return issued + "\n(This replaces the topic you were shown as up next.)"

    def _guard_spoken(self, brief: str) -> None:
        """Make sure a topic recorded without a reply is actually asked.

        Returning nothing assumes the model is speaking the question. In
        practice it sometimes said only "that's a great example" and stopped,
        or said nothing at all, and the topic went unasked.
        """
        if self._asked_since_heard:
            # It put the question up earlier in this same turn.
            return
        self._unasked_brief = brief
        self._unasked_prompted = False

        async def silent_check() -> None:
            await asyncio.sleep(UNSPOKEN_TOPIC_SECONDS)
            if self._awaiting_reply and not self._speaking and not self._reply_has_words:
                self._prompt_unasked()

        self._spawn(silent_check())

    def _prompt_unasked(self) -> None:
        # The brief stays pending until the question reaches the screen, so a
        # second move cannot skip it; the prompt itself is sent only once.
        brief = self._unasked_brief
        if brief is None or self._unasked_prompted or self._on_unspoken_topic is None:
            return
        self._unasked_prompted = True
        logger.info("previewed_topic_unasked")
        self._spawn(self._on_unspoken_topic(brief))

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def issue_first_topic(self) -> str | None:
        """Issue the opening topic up front, so the first question is the plan's.

        Left to the model, it skipped next_topic after the greeting and asked
        something of its own from the CV, and the planned warm-up then arrived
        as an awkward U-turn several minutes in.
        """
        return await self._issue()

    async def _issue(self) -> str | None:
        elapsed = self._elapsed()
        held = self._supervisor.held_seconds(elapsed)
        topic = self._supervisor.next_topic(elapsed)
        if topic is None:
            logger.info(
                "topics_exhausted", remaining_seconds=self._supervisor.remaining_seconds(elapsed)
            )
            return None
        self._heard_since_topic = False
        await self._on_topic(topic)
        upcoming = self._supervisor.peek(elapsed)
        self._preview_id = upcoming.question_id if upcoming else None
        logger.info(
            "topic_issued",
            question_id=topic.question_id,
            section=topic.section_index + 1,
            held_seconds=held,
            remaining_seconds=self._supervisor.remaining_seconds(elapsed),
        )
        brief = describe(topic)
        if upcoming is not None:
            brief += "\n\nUp next (do not ask it yet):\n" + describe(upcoming, now=False)
        return brief

    @function_tool
    async def show_on_screen(self, context: RunContext[None], question: str) -> str | None:
        """Put the question you are asking on the candidate's screen.

        Call this every time you ask something substantial, with the question
        phrased exactly as you said it aloud.
        """
        await self._on_display(question)
        self._mark_asked()
        logger.info("displayed", chars=len(question), awaiting_reply=self._awaiting_reply)
        # Any tool output makes the model take another turn. When it has just
        # spoken the question, that turn was used to ask it a second time, so
        # nothing is returned. When this call was its whole response to an
        # answer, returning nothing left the candidate in silence. A pipeline
        # voice runs this before its words are audible, so there the words
        # themselves are the evidence, not whether speech has started.
        if self._reply_has_words or not self._awaiting_reply:
            return None
        return "On screen. You have not spoken since their last answer: respond to it aloud now."

    @function_tool
    async def show_code(self, context: RunContext[None], snippet_id: str) -> str:
        """Show the candidate a file of their own code, by its id."""
        if snippet_id not in self._snippets:
            available = ", ".join(self._snippets) or "none"
            return f"No snippet with that id. Available: {available}"
        await self._on_code(snippet_id)
        self._mark_asked()
        logger.info("code_displayed", snippet_id=snippet_id)
        return "The code is on their screen. Give them a moment to read it before you ask."

    @function_tool
    async def time_check(self, context: RunContext[None]) -> str:
        """How much of the interview is left. Use it to decide how much to dig in."""
        remaining = self._supervisor.remaining_seconds(self._elapsed())
        left = len(self._supervisor.uncovered_questions())
        return (
            f"{remaining // 60} minutes {remaining % 60} seconds left, "
            f"{left} topics still to cover. Do not tell the candidate a number; "
            "just pace yourself."
        )

    @function_tool
    async def finish_interview(self, context: RunContext[None], reason: str) -> str | None:
        """End the interview once everything is covered, or if they ask to stop."""
        elapsed = self._elapsed()
        topics_left = self._supervisor.peek(elapsed) is not None
        if topics_left and not self._finish_challenged:
            # The model once ended a 15-minute interview after two minutes,
            # "all planned topics have been covered", on an empty tool result.
            # A second call still ends it, for a candidate who asked to stop.
            self._finish_challenged = True
            logger.warning("finish_refused", reason=reason[:120])
            return (
                "Not finished: planned topics and time remain. Carry on with the "
                "topic you are on. Only if the candidate has asked to stop, say "
                "goodbye and call finish_interview again."
            )
        logger.info("interviewer_finished", reason=reason[:120])
        await self._on_finish(reason)
        # Nothing returned: output would make the model speak again, and it
        # followed its goodbye with a second "The interview is now complete."
        return None


__all__ = [
    "COMPANY_FACTS",
    "INSTRUCTIONS",
    "INSTRUCTIONS_VERSION",
    "Interviewer",
    "build_instructions",
    "describe",
]
