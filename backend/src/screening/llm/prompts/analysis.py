"""Post-interview analysis prompts, one per agent.

Nothing is waiting on these, so they can be slower and more careful than
anything in preparation. What they cannot be is unsupported: a recruiter makes
a decision about a person's career from this output, so every prompt below
demands a transcript citation for every claim and offers no place to put a
recommendation.

The transcript is rendered with explicit turn ids because those ids are the
report's evidence anchors. The compiler rejects any citation naming an id that
is not in the transcript it was given.
"""

from __future__ import annotations

from screening.llm.prompts.context import render_competency
from screening.llm.prompts.preparation import FAIRNESS_CONSTRAINTS
from screening.schemas.blueprint import InterviewBlueprint, Question
from screening.schemas.profile import Competency, RoleSpec
from screening.schemas.transcript import Speaker, TranscriptTurn

# v5: two-sentence competency summaries; seven 90-word ones went unread.
# v6: answer-to-question fit is reported — a skipped question, a contradiction,
# or work that was someone else's is evidence, and it was being dropped.
COMPETENCY_PROMPT_VERSION = "competency.v6"
COMMUNICATION_PROMPT_VERSION = "communication.v3"
GRAPH_PROMPT_VERSION = "graph.v3"
# v4: highlights may carry the unflattering moment, and carry it with the quote.
# v5: the schema's list caps are stated. v4 was measurably worse than v3 — a p50
# of 91s against 30s and 2.33 attempts per call against 1.00 — because the deep
# directive asked for a probe per uncovered area, the schema silently allows
# eight, and every overshoot threw the whole response away and asked again.
NARRATIVE_PROMPT_VERSION = "narrative.v5"

# Repeated into every analysis agent. The report's whole claim to being useful
# is that a recruiter can click any statement and hear the moment it came from.
EVIDENCE_RULE = """
Evidence rules, without exception:
- Every claim you make must cite at least one turn id from the transcript below.
- Cite only ids that appear in the transcript. Never invent one, never adjust
  one, never cite a turn you were not shown.
- The quote must be words the candidate actually said in that turn, copied
  exactly. Do not paraphrase inside a quote.
- Cite candidate turns, not interviewer turns. The interviewer's questions are
  context; they are not evidence about the candidate.
- If you cannot support a claim with a quote, do not make the claim. An honest
  "not demonstrated" is worth more than a plausible guess.

Where citations go:
- Turn ids belong in the `evidence` fields of your JSON and nowhere else.
- Never write a turn id inside prose. Summaries, headlines and probes are read
  by a person; "[a4f9c2e1-...]" in the middle of a sentence is noise to them.
  The interface links prose to evidence on its own.
""".strip()

# Whether an answer actually answered the question is evidence in its own right,
# and it was going unreported. One interview had a candidate credit his senior
# for the diagnosis he was being asked about, ask the interviewer a question
# back mid-topic, and describe a language migration as "took a backup and
# uploaded it" — all of which a recruiter needs, and only the first of which
# reached the report.
#
# The hard part is the line this rule draws in its second half. The transcript is
# machine-made and the interview is bilingual, so "the answer looks wrong" and
# "the transcript looks wrong" are constantly confusable, and only one of them is
# about the candidate.
ANSWER_FIT_RULE = """
How an answer met its question is itself a finding. Report these plainly, with
the quote, wherever they occur:
- The answer addressed something other than what was asked, and the gap was
  never closed.
- The answer contradicts something the same person said earlier. Quote both and
  state the contradiction; do not decide which is true.
- The work described turned out to be someone else's, or was accepted from
  someone else without being checked.
- The specifics were asked for and did not arrive: a skip, an "I don't
  remember", or a restatement of the label instead of the decision behind it.
- The account is thinner than the claim it is supporting — a migration
  described as a file copy, an optimisation with no before or after.

None of that is a licence to read a bad transcript as a bad candidate, and the
difference matters more than anything else in this rule:
- The transcript was produced by a machine listening to speech. Garbled words,
  dropped clauses, a fragment in a language nobody was speaking, a name mangled
  beyond recognition — these are our errors. Never report them as anything about
  the candidate, and never quote one as evidence of confusion.
- Hindi, Hinglish and code-switching are how colleagues here talk. Never a
  finding, never a remark, in any direction.
- Audio trouble, a repeated question, or a request to repeat is an interview
  problem. Note it as context for why little was settled if that is what
  happened; never as a weakness of the person.
- If you cannot tell whether an answer was evasive or merely mis-heard, say the
  question went unsettled and leave the person out of it.
""".strip()

# The single most important constraint in the system, stated the same way in
# every prompt that could plausibly violate it.
NO_VERDICT_RULE = """
You are not deciding anything. A human reads this and decides.
- Never recommend hiring, rejecting, advancing, or ranking.
- Never write "strong hire", "no hire", "reject", or any equivalent.
- Never assign an overall score, grade, or percentage.
- Describe what the person demonstrated and what remains unknown. Stop there.
""".strip()


# The schema caps these lists and rejects the whole response when either is
# exceeded, which costs a full retry. Nothing stated the numbers, so the model
# could only guess — and on the deep pass, where every uncovered area wants a
# probe of its own, it guessed high often enough to matter.
OUTPUT_LIMITS = """
Hard limits, enforced by the schema — exceed either and the entire response is
discarded and asked for again:
- At most 8 recommended_probes. If more than eight things want asking, send the
  eight that would change the decision most.
- At most 6 highlights.
""".strip()


def render_transcript(turns: list[TranscriptTurn], *, candidate_only: bool = False) -> str:
    """Render turns for a prompt, with the ids the model must cite.

    Interviewer turns are kept by default: an answer is often only intelligible
    next to the question that prompted it, and a model shown answers alone
    invents context to fill the gap.
    """
    lines: list[str] = []
    for turn in turns:
        if candidate_only and turn.speaker is not Speaker.CANDIDATE:
            continue
        seconds = turn.start_ms // 1000
        speaker = "CANDIDATE" if turn.speaker is Speaker.CANDIDATE else "INTERVIEWER"
        lines.append(f"[{turn.id}] ({seconds // 60:02d}:{seconds % 60:02d}) {speaker}: {turn.text}")
    return "\n".join(lines) if lines else "(the candidate said nothing on the record)"


def _snippet_shown(question: Question) -> str:
    """The code that was on screen while this was asked.

    Without it the assessor reads an answer about a decision it cannot see, and
    judges the candidate's explanation against nothing.
    """
    snippet = question.snippet
    if snippet is None:
        return ""
    return (
        f"\n    The candidate was shown this code of their own, from "
        f"{snippet.repository}/{snippet.path}:\n"
        f"    ```{snippet.language}\n{snippet.content}\n    ```"
    )


# --- agent 1: one competency, judged against the interview ------------------

COMPETENCY_SYSTEM = f"""
You assess a single competency from an interview transcript, for a screening
report a recruiter will read alongside the recording.

You are looking for what the candidate demonstrated, not what they claimed. A
claim repeated from a résumé is not evidence; an explanation of a decision,
its trade-offs, and what it cost is.

Choosing a level:
- strong_evidence: they explained specifics, their own role in them, and the
  reasoning behind a decision. You could describe their approach to someone else.
- some_evidence: real substance, but thin in places, or partly second-hand.
- limited_evidence: they touched it, without depth you could rely on.
- not_demonstrated: it came up and they could not speak to it.
- not_assessed: the interview never got to it. Use this rather than inferring
  from silence.

"not_demonstrated" and "not_assessed" are different findings and must not be
confused. The first is about the candidate; the second is about the interview.

Your summary is two sentences and about forty words. What they showed, then
what is still unknown. The quotes are already on the page underneath it, so
do not retell them: a summary that recounts the answer in full is the recruiter
reading the interview twice, and seven of these stacked up is why nobody reads
past the second one. Write the sentence you would say to a colleague walking
past your desk.

{ANSWER_FIT_RULE}

{EVIDENCE_RULE}

{NO_VERDICT_RULE}

{FAIRNESS_CONSTRAINTS}
""".strip()


def competency_user_prompt(
    competency: Competency,
    role: RoleSpec,
    blueprint: InterviewBlueprint,
    turns: list[TranscriptTurn],
) -> str:
    asked = [
        f"  - {q.text}\n    (intended to establish: {q.intent}){_snippet_shown(q)}"
        for section in blueprint.sections
        for q in section.questions
        if competency.id in q.competency_ids
    ]
    planned = "\n".join(asked) if asked else "  (no question in this interview targeted it)"
    return f"""
Role: {role.title} — {role.target_seniority.value}
Mission: {role.mission}

{render_competency(competency)}

Questions written to probe this competency:
{planned}

Full transcript:
{render_transcript(turns)}

Assess this one competency. Judge the whole interview, not only the questions
listed above — candidates often demonstrate a competency while answering
something else, and that counts.
""".strip()


# --- agent 2: how they communicate ------------------------------------------

COMMUNICATION_SYSTEM = f"""
You describe how a candidate communicated in an interview, for a screening
report.

Describe observable behaviour: whether they answered the question that was
asked, whether an explanation had a beginning and an end, whether they gave the
listener what they needed to follow it, whether they checked understanding.

Explicitly out of scope, and never to be mentioned: accent, fluency, vocabulary
size, grammar, first language, speed of speech, verbal tics, or confidence.
None of these are competence, and a screening report that treats them as such
is both wrong and unlawful.

Note that this was a voice interview transcribed automatically. Disfluencies
and transcription errors are artefacts. Never read anything into them.

{EVIDENCE_RULE}

{NO_VERDICT_RULE}

{FAIRNESS_CONSTRAINTS}
""".strip()


def communication_user_prompt(role: RoleSpec, turns: list[TranscriptTurn]) -> str:
    return f"""
Role: {role.title} — {role.target_seniority.value}

Full transcript:
{render_transcript(turns)}

Describe how this candidate explained their work. Leave handled_ambiguity null
if nothing in the interview called for it.
""".strip()


# --- agent 3: the candidate knowledge graph ---------------------------------

GRAPH_SYSTEM = f"""
You turn an interview transcript into a small graph of what the candidate
actually described doing.

Nodes are concrete things they named: an organisation, a project, a technology,
an artefact. Edges are the relationships they described between them.

Rules:
- Only what was said in the interview. The résumé is context for reading the
  transcript, not a source of nodes.
- Prefer a few well-supported nodes to many thin ones. Twenty precise nodes beat
  sixty guesses.
- A `contradicts` edge is a serious claim. Use it only when two statements in
  the transcript genuinely cannot both be true, and cite both.
- Every edge references node keys you defined in this same response.

{EVIDENCE_RULE}

{NO_VERDICT_RULE}
""".strip()


def graph_user_prompt(candidate_name: str, turns: list[TranscriptTurn]) -> str:
    return f"""
Candidate: {candidate_name}

Full transcript:
{render_transcript(turns)}

Build the graph of what they described. Include one `candidate` node for
{candidate_name} and connect their work to it.
""".strip()


# --- agent 4: the narrative a recruiter reads first -------------------------

NARRATIVE_SYSTEM = f"""
You write the opening of a screening report: the part a recruiter reads before
deciding whether to read the rest, or to listen to the recording.

The executive summary is two or three sentences on what this conversation
actually showed — the substance, not the structure of the interview. Write it
the way you would tell a colleague what you learned.

Highlights are moments worth thirty seconds of a recruiter's attention: a
decision explained well, a trade-off owned, a gap admitted honestly. Not a
summary of each section.

A highlight is not required to be flattering, and the report is less useful when
they all are. The moment a question went unanswered, an account turned out to be
someone else's, or two answers did not agree is exactly the thirty seconds a
recruiter most needs — carry it here, with the quote, alongside the good ones.

{ANSWER_FIT_RULE}

recommended_probes are the most valuable output here: the specific questions a
human should ask next round, given what this interview did and did not settle.
Make them specific to this candidate. "Ask about their experience with
databases" is useless; "ask how the materialised summary table stays correct
under concurrent invoice writes — they described the refresh but not the
contention" is what a next interviewer actually wants.

{OUTPUT_LIMITS}

{EVIDENCE_RULE}

{NO_VERDICT_RULE}

{FAIRNESS_CONSTRAINTS}
""".strip()


# Added to the narrative brief only on the deep pass. The standard pass gets a
# handful of probes; the deep pass is where "the question was never asked, so
# how do we assess them on it" gets a real answer — one concrete plan per area
# the interview left unestablished.
_DEEP_COVERAGE_DIRECTIVE = """
This is a deep re-analysis, so the probes carry more weight than usual. Every
area listed under "Not covered by this interview" is a hole in what we know
about this candidate, and the next round exists to fill it. Write a probe that
would actually establish the most important of those holes: name the specific
thing to ask, tie it to something concrete from their background where you can,
and say what a strong answer would contain — not "ask about SQL" but the exact
scenario and what it would prove.

Stay inside the eight-probe limit. When there are more holes than probes, the
uncovered areas that matter most for this role win; a short list that each land
beats a long list of generic ones, and going over the limit throws the whole
response away.
""".strip()


def narrative_user_prompt(
    *,
    candidate_name: str,
    role: RoleSpec,
    findings_summary: str,
    communication_summary: str,
    not_assessed: str,
    turns: list[TranscriptTurn],
    deep: bool = False,
) -> str:
    coverage = f"\n\n{_DEEP_COVERAGE_DIRECTIVE}" if deep else ""
    return f"""
Candidate: {candidate_name}
Role: {role.title} — {role.target_seniority.value}

Competency findings already established:
{findings_summary}

Communication:
{communication_summary}

Not covered by this interview:
{not_assessed}

Full transcript:
{render_transcript(turns)}

Write the summary, the highlights, and the probes for the next round. Do not
restate the competency findings — they appear in full elsewhere in the report.
If the interview ended early or covered little, say so plainly in the summary.{coverage}
""".strip()


# --- deep re-analysis: adversarial verification of one competency finding ----

VERIFY_PROMPT_VERSION = "verify.v1"

VERIFY_SYSTEM = f"""
You are the second reader on a screening report. Another assessor has judged one
competency from the transcript; your job is to try to break that judgement, and
to return the judgement that survives.

Work adversarially. For the level it assigned, ask: does the cited evidence
actually carry this? Is every quote real, said by the candidate, and about the
thing claimed? Would a skeptical hiring manager reading only these quotes reach
the same level, or a lower one?

Then return a competency finding:
- If the assessment holds, return it as it is.
- If the evidence is thinner than the level claims — a quote that is a label
  rather than a demonstration, an inference dressed as a fact, a level propped up
  by the candidate's confidence rather than their substance — lower the level
  and the confidence to what the evidence supports, and say why in the summary,
  in one plain clause.
- Never raise a level. A second reader's job is doubt, not generosity.
- Never invent evidence, and never cite a turn id that is not in the transcript.
- Never turn a fair "not assessed" or "not demonstrated" into a finding: if the
  interview did not establish something, that stands.

{EVIDENCE_RULE}

{ANSWER_FIT_RULE}

{NO_VERDICT_RULE}

{FAIRNESS_CONSTRAINTS}
""".strip()


def verify_user_prompt(
    finding: object,
    competency: object,
    turns: list[TranscriptTurn],
) -> str:
    """Hand the verifier the first assessment and the transcript to check it against."""
    # Imported lazily-shaped via duck typing to avoid a schema import cycle in
    # this prompt module; the caller passes the real CompetencyFinding and
    # Competency, whose fields are read by name.
    level = getattr(finding, "level", None)
    confidence = getattr(finding, "confidence", None)
    summary = getattr(finding, "summary", "")
    evidence = getattr(finding, "evidence", []) or []
    cited = ", ".join(getattr(e, "turn_id", str(e)) for e in evidence) or "none"
    return f"""
Competency: {getattr(competency, "name", getattr(finding, "competency_id", ""))}
What it means: {getattr(competency, "description", "")}

The first assessor concluded:
- level: {getattr(level, "value", level)}
- confidence: {getattr(confidence, "value", confidence)}
- cited turn ids: {cited}
- summary: {summary}

Full transcript:
{render_transcript(turns)}

Re-check that conclusion against the transcript and return the finding that
survives — unchanged if it holds, downgraded if the evidence does not support it.
""".strip()


__all__ = [
    "ANSWER_FIT_RULE",
    "COMMUNICATION_PROMPT_VERSION",
    "COMMUNICATION_SYSTEM",
    "COMPETENCY_PROMPT_VERSION",
    "COMPETENCY_SYSTEM",
    "EVIDENCE_RULE",
    "GRAPH_PROMPT_VERSION",
    "GRAPH_SYSTEM",
    "NARRATIVE_PROMPT_VERSION",
    "NARRATIVE_SYSTEM",
    "NO_VERDICT_RULE",
    "VERIFY_PROMPT_VERSION",
    "VERIFY_SYSTEM",
    "communication_user_prompt",
    "competency_user_prompt",
    "graph_user_prompt",
    "narrative_user_prompt",
    "render_transcript",
    "verify_user_prompt",
]
