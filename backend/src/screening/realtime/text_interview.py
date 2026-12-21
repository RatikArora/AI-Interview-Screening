"""Take a prepared interview in the terminal, as text.

The interviewer runs on the same brief, tools and supervisor as the live voice
call; only the model differs (Claude in place of the realtime voice model). It
is for seeing how the interviewer behaves: which questions it asks, when it
moves on, and every tool decision it makes. Answer yourself, or let a
simulated candidate answer from a persona.

It reads the interview and changes nothing: no status, transcript or report is
written, so a prepared interview can be taken here as often as you like and
still be sent to a real candidate.

    make interview                      # list interviews you can take
    make interview id=<interview id>    # answer the questions yourself
    make interview id=<id> sim=1        # watch a simulated candidate answer

One rule of the realtime API is reproduced because the interviewer's
instructions depend on it: a tool that returns output makes the interviewer
speak again at once, and a tool that returns nothing does not.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import sys
import textwrap
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anthropic
from sqlalchemy import select

from screening.core.config import settings
from screening.core.logging import configure_logging
from screening.db.models import Candidate, Interview, Role
from screening.db.session import session_scope
from screening.domain.supervisor import Supervisor, Topic
from screening.realtime import interviewer as interviewer_module
from screening.realtime.conversation import opening_instructions
from screening.realtime.interviewer import Interviewer, build_instructions
from screening.schemas.blueprint import InterviewBlueprint
from screening.schemas.interview_brief import render_interview_brief
from screening.schemas.profile import RoleSpec

TOOL_NAMES = ("next_topic", "show_on_screen", "show_code", "time_check", "finish_interview")
DEFAULT_MODEL = "claude-sonnet-5"
CANDIDATE_MODEL = "claude-haiku-4-5"
# Simulated time: the interviewer's pacing reads the clock, so it advances by
# how long each line would take to say aloud.
WORDS_PER_SECOND = 2.6
CANDIDATE_PAUSE_SECONDS = 1.5
MAX_EXCHANGES = 60
STOP_WORDS = {"/quit", "/stop", "/exit"}

SIMULATED_CANDIDATE = """You are {name}, a candidate in a live spoken screening \
interview for the role below. Answer as this person would, from the background \
below: first person, natural speech, two to five sentences, no lists or \
markdown. Say so honestly when you do not know something.

Role: {role}

Background:
{background}"""


@dataclass
class Prepared:
    blueprint: InterviewBlueprint
    role: RoleSpec
    role_title: str
    job_description: str
    candidate_name: str
    recruiter_notes: str | None
    resume_text: str


@dataclass
class Tally:
    """What the run is checked for: did it stay on plan, and ever go quiet?"""

    topics: list[str] = field(default_factory=list)
    quiet_moves: int = 0
    moves_with_reply: int = 0
    refused: int = 0
    unasked_prompts: int = 0
    silent_turns: int = 0
    finished: bool = False


class Printer:
    """Terminal output; plain when piped to a file."""

    def __init__(self, verbose: bool, log: Path | None) -> None:
        self.verbose = verbose
        self.color = sys.stdout.isatty()
        self.log = log.open("w") if log else None
        self.started = time.monotonic()

    def _c(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color else text

    def record(self, kind: str, **fields: Any) -> None:
        if self.log:
            self.log.write(json.dumps({"kind": kind, **fields}, ensure_ascii=False) + "\n")
            self.log.flush()

    def say(self, who: str, text: str, clock: float) -> None:
        stamp = f"{int(clock) // 60}:{int(clock) % 60:02d}"
        label = self._c("1;36" if who == "Interviewer" else "1;33", who)
        body = textwrap.fill(text, width=96, subsequent_indent="  ")
        print(f"\n{self._c('2', stamp)} {label}\n  {body}", flush=True)
        self.record("said", who=who, at=round(clock), text=text)

    def note(self, text: str, **fields: Any) -> None:
        if self.verbose:
            print(self._c("2", f"  · {text}"), flush=True)
        self.record("tool", note=text, **fields)

    def banner(self, text: str) -> None:
        print(self._c("1", text), flush=True)


async def recent_interviews(limit: int = 15) -> list[tuple[str, str, str, str]]:
    async with session_scope() as db:
        rows = await db.execute(
            select(Interview.id, Interview.status, Candidate.full_name, Role.title)
            .join(Candidate, Candidate.id == Interview.candidate_id)
            .join(Role, Role.id == Interview.role_id)
            .where(Interview.blueprint.is_not(None))
            .order_by(Interview.created_at.desc())
            .limit(limit)
        )
        return [(str(r[0]), r[1], r[2], r[3]) for r in rows.all()]


async def load(interview_id: str) -> Prepared:
    """Everything the live worker loads, read without changing the interview."""
    async with session_scope() as db:
        interview = (
            await db.execute(select(Interview).where(Interview.id == interview_id))
        ).scalar_one_or_none()
        if interview is None or interview.blueprint is None:
            raise SystemExit(
                f"No prepared interview {interview_id}. Run `make interview` to list them."
            )
        role = (await db.execute(select(Role).where(Role.id == interview.role_id))).scalar_one()
        candidate = (
            await db.execute(select(Candidate).where(Candidate.id == interview.candidate_id))
        ).scalar_one()
        if role.role_spec is None:
            raise SystemExit("That interview's role has no specification yet.")
        return Prepared(
            blueprint=InterviewBlueprint.model_validate(interview.blueprint),
            role=RoleSpec.model_validate(role.role_spec),
            role_title=role.title,
            job_description=role.description_text or "",
            candidate_name=candidate.full_name,
            recruiter_notes=render_interview_brief(
                interview.difficulty, interview.focus_areas, interview.recruiter_notes
            ),
            resume_text=_resume_text(candidate),
        )


def _resume_text(candidate: Candidate) -> str:
    for name in ("resume_text", "profile_text", "summary"):
        value = getattr(candidate, name, None)
        if isinstance(value, str) and value.strip():
            return value[:6000]
    profile = getattr(candidate, "profile", None)
    if profile:
        return json.dumps(profile, ensure_ascii=False)[:6000]
    return "(no background on file: invent a plausible, modest one and keep it consistent)"


def tool_schemas(agent: Interviewer) -> list[dict[str, Any]]:
    """The interviewer's own tools, described from their signatures and docstrings."""
    schemas = []
    for name in TOOL_NAMES:
        fn = _callable(agent, name)
        params = [
            p
            for p in inspect.signature(fn).parameters.values()
            if p.name not in ("self", "context")
        ]
        schemas.append(
            {
                "name": name,
                "description": inspect.cleandoc(fn.__doc__ or name),
                "input_schema": {
                    "type": "object",
                    "properties": {p.name: {"type": "string"} for p in params},
                    "required": [p.name for p in params],
                },
            }
        )
    return schemas


def _callable(agent: Interviewer, name: str) -> Callable[..., Any]:
    tool: Any = getattr(type(agent), name)
    fn: Callable[..., Any] = (
        getattr(tool, "__wrapped__", None) or getattr(tool, "_func", None) or tool
    )
    return fn


async def call_tool(agent: Interviewer, name: str, args: dict[str, Any]) -> Any:
    if name not in TOOL_NAMES:
        return f"There is no tool called {name}."
    try:
        return await _callable(agent, name)(agent, None, **args)
    except TypeError as error:
        # The model left out an argument; the voice SDK answers the same way.
        return f"That call was malformed ({error}). Call it again with every argument."


class TextInterview:
    def __init__(self, prepared: Prepared, *, model: str, simulate: bool, out: Printer) -> None:
        self.p = prepared
        self.model = model
        self.simulate = simulate
        self.out = out
        self.clock = 0.0
        self.tally = Tally()
        self.unasked: list[str] = []
        self.client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value()
        )
        self.instructions = build_instructions(
            prepared.blueprint,
            prepared.role,
            job_description=prepared.job_description,
            candidate_name=prepared.candidate_name,
            recruiter_notes=prepared.recruiter_notes,
        )
        self.snippets = {
            s.id: s
            for section in prepared.blueprint.sections
            for q in section.questions
            if (s := q.snippet) is not None
        }
        self.agent = Interviewer(
            instructions=self.instructions,
            supervisor=Supervisor(blueprint=prepared.blueprint),
            elapsed_seconds=lambda: int(self.clock),
            on_topic=self._on_topic,
            on_finish=self._on_finish,
            on_display=self._on_display,
            on_code=self._on_code,
            snippets=dict(self.snippets),
            on_unspoken_topic=self._on_unasked,
        )
        # The live guards wait for audio; in text the turn is already complete.
        interviewer_module.UNSPOKEN_TOPIC_SECONDS = 0.0
        interviewer_module.DISPLAY_GRACE_SECONDS = 0.0
        self.tools = tool_schemas(self.agent)

    async def _on_topic(self, topic: Topic) -> None:
        self.tally.topics.append(topic.question_id)
        self.out.note(
            f"topic {len(self.tally.topics)}: {topic.section_title} — {topic.text}",
            question_id=topic.question_id,
        )

    async def _on_finish(self, reason: str) -> None:
        self.tally.finished = True
        self.out.note(f"finished: {reason}")

    async def _on_display(self, question: str) -> None:
        self.out.note(f"on screen: {question}")

    async def _on_code(self, snippet_id: str) -> None:
        snippet = self.snippets.get(snippet_id)
        if snippet is not None:
            print(textwrap.indent(snippet.content, "    │ "), flush=True)
            self.out.record("code", snippet_id=snippet_id, path=snippet.path)

    async def _on_unasked(self, brief: str) -> None:
        self.tally.unasked_prompts += 1
        self.unasked.append(brief)
        self.out.note("moved on without asking the topic: prompting it to ask")

    async def interviewer_turn(self, history: list[dict[str, Any]]) -> tuple[str, list[Any]]:
        """Run the interviewer until it waits for the candidate.

        Returns what it said and the results of tools that asked for no reply;
        those reach the model alongside the candidate's answer, as in a call.
        """
        said: list[str] = []
        while True:
            response = await self.client.messages.create(
                model=self.model,
                max_tokens=800,
                system=self.instructions,
                tools=self.tools,  # type: ignore[arg-type]
                messages=history,  # type: ignore[arg-type]
            )
            history.append({"role": "assistant", "content": response.content})
            text = " ".join(b.text for b in response.content if b.type == "text").strip()
            if text:
                self.agent.interviewer_state("speaking")
                said.append(text)
                self.clock += len(text.split()) / WORDS_PER_SECOND
            results: list[dict[str, Any]] = []
            reply_required = False
            for block in response.content:
                if block.type != "tool_use":
                    continue
                result = await call_tool(self.agent, block.name, dict(block.input))
                self._count(block.name, result)
                self.out.note(
                    f"{block.name}({_args(block.input)}) → "
                    + ("nothing (no reply needed)" if result is None else _short(result)),
                )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": "" if result is None else str(result),
                    }
                )
                reply_required = reply_required or result is not None
            if text:
                # In a call the transcript and the tool calls land with the audio.
                self.agent.interviewer_said(text)
                self.agent.interviewer_state("listening")
            await asyncio.gather(*list(self.agent._pending))
            if self.unasked:
                brief = self.unasked.pop()
                history.append(
                    {
                        "role": "user",
                        "content": [
                            *results,
                            {
                                "type": "text",
                                "text": "[Instruction for this turn] Briefly acknowledge "
                                "their last answer, then ask this topic. It is already "
                                "recorded, so do not call next_topic:\n" + brief,
                            },
                        ],
                    }
                )
                continue
            if reply_required and not self.tally.finished:
                history.append({"role": "user", "content": results})
                continue
            return " ".join(said), results

    def _count(self, name: str, result: Any) -> None:
        if name != "next_topic":
            return
        if result is None:
            self.tally.quiet_moves += 1
        elif str(result).startswith("Not yet"):
            self.tally.refused += 1
        else:
            self.tally.moves_with_reply += 1

    async def candidate_answer(self, question: str, chat: list[dict[str, Any]]) -> str | None:
        if not self.simulate:
            try:
                answer = await asyncio.to_thread(input, "\nYou > ")
            except EOFError:
                return None
            return None if answer.strip().lower() in STOP_WORDS else answer.strip() or "(silence)"
        chat.append({"role": "user", "content": question or "(silence)"})
        reply = await self.client.messages.create(
            model=CANDIDATE_MODEL,
            max_tokens=400,
            system=SIMULATED_CANDIDATE.format(
                name=self.p.candidate_name, role=self.p.role_title, background=self.p.resume_text
            ),
            messages=chat,  # type: ignore[arg-type]
        )
        answer = "".join(b.text for b in reply.content if b.type == "text").strip()
        chat.append({"role": "assistant", "content": answer})
        return answer

    async def run(self) -> Tally:
        planned = sum(len(s.questions) for s in self.p.blueprint.sections)
        self.out.banner(
            f"{self.p.candidate_name} · {self.p.role_title} · {planned} planned questions · "
            f"interviewer model {self.model}"
        )
        if not self.simulate:
            self.out.banner("Type your answers. /quit to stop.")
        first = await self.agent.issue_first_topic()
        history: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": "[Instruction for this turn] "
                + opening_instructions(self.p.blueprint, self.p.candidate_name, first_topic=first),
            }
        ]
        chat: list[dict[str, Any]] = []
        for _ in range(MAX_EXCHANGES):
            said, pending = await self.interviewer_turn(history)
            if said:
                self.out.say("Interviewer", said, self.clock)
            else:
                self.tally.silent_turns += 1
                self.out.note("the interviewer said nothing this turn")
            if self.tally.finished:
                break
            answer = await self.candidate_answer(said, chat)
            if answer is None:
                break
            if self.simulate:
                self.out.say(self.p.candidate_name, answer, self.clock)
            else:
                self.out.record("said", who="candidate", at=round(self.clock), text=answer)
            self.clock += CANDIDATE_PAUSE_SECONDS + len(answer.split()) / WORDS_PER_SECOND
            self.agent.candidate_spoke()
            history.append(
                {"role": "user", "content": [*pending, {"type": "text", "text": answer}]}
            )
        self.summary(planned)
        return self.tally

    def summary(self, planned: int) -> None:
        t = self.tally
        lines = [
            f"{len(t.topics)} of {planned} planned topics asked"
            f" in {self.clock / 60:.1f} simulated minutes",
            f"moves without a pause: {t.quiet_moves},"
            f" with an extra round trip: {t.moves_with_reply}",
            f"refused moves: {t.refused}, prompted to ask a skipped topic: {t.unasked_prompts}",
            f"turns where the interviewer said nothing: {t.silent_turns}",
            "ended by the interviewer" if t.finished else "stopped before the interviewer finished",
        ]
        self.out.banner("\n— " + "\n— ".join(lines))
        self.out.record("summary", planned=planned, minutes=round(self.clock / 60, 1), **vars(t))


def _args(args: Any) -> str:
    return ", ".join(f"{k}={_short(v, 50)!r}" for k, v in dict(args).items())


def _short(value: Any, limit: int = 110) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("interview_id", nargs="?", help="omit to list interviews")
    parser.add_argument("--simulate", action="store_true", help="a simulated candidate answers")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="the interviewer's model")
    parser.add_argument("--log", type=Path, help="write every event as JSON lines here")
    parser.add_argument("--quiet", action="store_true", help="hide tool decisions")
    args = parser.parse_args(argv)
    configure_logging()
    # The service's own log lines would bury the conversation.
    logging.getLogger().setLevel(logging.WARNING)

    if not args.interview_id:
        rows = await recent_interviews()
        if not rows:
            print("No prepared interviews yet. Create one in the console first.")
            return 1
        print("Prepared interviews (newest first):\n")
        for interview_id, status, name, title in rows:
            print(f"  {interview_id}  {status:<12} {name} · {title}")
        print("\nmake interview id=<id>          answer yourself")
        print("make interview id=<id> sim=1    watch a simulated candidate")
        return 0

    prepared = await load(args.interview_id)
    out = Printer(verbose=not args.quiet, log=args.log)
    session = TextInterview(prepared, model=args.model, simulate=args.simulate, out=out)
    await session.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
