# AI Interview Screening

A first-round screening interviewer that speaks with candidates in real time, then writes an evidence-backed report for the recruiter. **A person still decides**: the system never rejects anyone. It gives the recruiter a transcript, a recording and a report in which every claim cites what the candidate actually said.

![Candidates](docs/screenshots/candidates.jpg)

| Role picker | Roles registry |
| --- | --- |
| ![Role picker](docs/screenshots/role-picker.jpg) | ![Roles](docs/screenshots/roles.jpg) |

### The report

From a test interview with a fictional candidate. The summary is written for the recruiter; every competency rating quotes the answer it rests on, with a timestamp into the transcript.

![Report summary](docs/screenshots/report.jpg)

| Evidence per competency | Transcript |
| --- | --- |
| ![Competencies with quoted evidence](docs/screenshots/report-competencies.jpg) | ![Transcript](docs/screenshots/report-transcript.jpg) |

| Cost of one interview | Operations |
| --- | --- |
| ![Cost per model call](docs/screenshots/report-cost.jpg) | ![Operations](docs/screenshots/operations.jpg) |

---

## Contents

- [How it works](#how-it-works)
- [Architecture](#architecture)
- [The interview lifecycle](#the-interview-lifecycle)
- [Preparation: résumé and JD in, blueprint out](#preparation)
- [The live interview](#the-live-interview)
- [Analysis: transcript in, report out](#analysis)
- [Models and cost control](#models-and-cost-control)
- [Reliability and observability](#reliability-and-observability)
- [Security and privacy](#security-and-privacy)
- [Tech stack](#tech-stack)
- [Repository layout](#repository-layout)
- [Running it](#running-it)
  - [Taking an interview in the terminal](#taking-an-interview-in-the-terminal)
- [Testing and quality gates](#testing-and-quality-gates)
- [Known limitations](#known-limitations)

---

## How it works

1. **The recruiter drops in a résumé** and picks a role (imported from a job board, or pasted). They choose the difficulty, the length and any focus areas, and add free-text notes on how to run the interview.
2. **Preparation runs in the background.** A pipeline of small model agents reads the résumé and the job description, plans which competencies to probe, writes the questions, and compiles a time-budgeted *blueprint*. The recruiter can read every question before a link goes out.
3. **The recruiter sends a single-use link.** The system sends no email. It composes the message and the recruiter sends it from their own account. Only a hash of the link is stored.
4. **The candidate joins in the browser.** A device check confirms the mic and camera work, the candidate gives explicit consent, and then a voice interviewer greets them by name, explains the format and waits for them to be ready.
5. **The interview is a conversation, not a reading.** The interviewer listens until the candidate has finished, stops talking the moment they start, and moves between topics only after the candidate has actually answered.
6. **After the call, analysis runs.** Independent assessors read the transcript per competency. A writer composes the report, and a compiler drops any claim whose citation does not point at a real transcript turn.
7. **The recruiter reads the report** with the transcript, the recording and the cost of the interview, and makes the call.

---

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        RC[Recruiter console<br/>React + Vite]
        CA[Candidate app<br/>React + livekit-client]
    end

    subgraph Backend
        API[FastAPI<br/>REST API]
        W[Celery worker<br/>preparation · analysis]
        B[Celery beat<br/>reconcile · expire · purge]
        AG[Voice agent worker<br/>LiveKit Agents]
    end

    subgraph Data
        PG[(Postgres<br/>system of record)]
        R[(Redis<br/>queue · rate limits ·<br/>transcript checkpoints)]
        S3[(S3 / MinIO<br/>recordings)]
    end

    subgraph Providers
        LK[LiveKit server<br/>WebRTC rooms · egress]
        OAI[Voice: OpenAI Realtime<br/>or Claude + ElevenLabs<br/>or Claude + local Whisper/Kokoro]
        LLM[Anthropic / OpenAI<br/>text models]
    end

    RC -- HTTPS --> API
    CA -- HTTPS --> API
    CA <-- WebRTC audio/video --> LK
    API -- dispatch job --> LK
    LK -- job --> AG
    AG <-- audio --> OAI
    AG --> PG
    AG --> R
    API --> PG
    API --> R
    R --> W
    B --> R
    W --> PG
    W --> LLM
    LK -- egress --> S3
    API -- signed URLs --> S3
```

**Why it is split this way:**

- **Two phases, deliberately.** Everything slow and expensive (reading the résumé, planning, writing questions, judging answers) happens *before* or *after* the call. During the call, the only thing on the hot path is a speech-to-speech model with a short, prepared brief. That keeps the interviewer's response latency conversational.
- **OpenAI is optional; Claude is not.** The voice stack is chosen from the keys present (`realtime/speech.py`, overridable with `VOICE_PROVIDER`):

  | Keys set | Live interview | Text tiers |
  | --- | --- | --- |
  | OpenAI | `gpt-realtime` hears and speaks in one model | as configured |
  | no OpenAI, ElevenLabs | ElevenLabs speech-to-text → Claude as the interviewer → ElevenLabs voice | OpenAI tiers fall back to Claude |
  | neither | Whisper and Kokoro on this machine (free, offline; `make voice-models`) → Claude | OpenAI tiers fall back to Claude |

  All three run the same interviewer brief, tools, topic plan and turn-taking rules; only the models differ. The speech-to-speech model is the most natural and replies fastest (about 2 s); the pipelines add a transcription and a synthesis step to every turn, and the local voice, which shares the machine's processor, takes several seconds.
- **The voice agent is its own process.** LiveKit dispatches one job per interview to a pool of agent workers that keep a warm process ready. The API never holds a WebRTC connection.
- **Postgres is the system of record; Redis is disposable.** Redis holds the Celery queue, rate-limit counters and per-turn transcript checkpoints. If you lose Redis, you lose the last few seconds of an in-flight checkpoint, never a stored interview.
- **Celery for anything that can take more than a request.** Preparation and analysis are fan-out pipelines that run for tens of seconds. Beat runs housekeeping: expiring links, purging data past retention, and closing out interviews whose live job died.

---

## The interview lifecycle

Every interview moves through an explicit state machine. Illegal transitions raise instead of silently corrupting state (`services/interviews/status.py`).

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> preparing
    preparing --> ready
    preparing --> failed
    ready --> in_progress: candidate joins
    in_progress --> in_progress: reconnects
    in_progress --> completed: answered at least once
    in_progress --> abandoned: declined consent, or no answer
    completed --> analysed: report written
    ready --> expired: link lapsed
    failed --> preparing: retry
    expired --> preparing: re-prepare
    abandoned --> preparing: re-prepare
    analysed --> [*]
```

An interview where the candidate answered anything is **completed and analysed**, even if they left early or the call dropped. The report's coverage shows how much was actually assessed. Only a declined consent, or an ending before a single answer, is abandoned.

---

## Preparation

`services/preparation/` runs once per interview, before the candidate joins. Latency is irrelevant here; quality and cost are not.

```mermaid
flowchart LR
    CV[Résumé] --> EP[extract_profile]
    JD[Job description] --> ER[extract_role]
    GH[GitHub repos<br/>optional] -.-> PL
    EP --> PL[plan_interview]
    ER --> PL
    PL --> WS1[write_section]
    PL --> WS2[write_section]
    PL --> WSN[write_section ×N]
    PL --> WV[write_voice]
    WS1 --> C[compile]
    WS2 --> C
    WSN --> C
    WV --> C
    C --> BP[(Blueprint)]
```

- **Three waves.**
  1. The two extractions are independent and run together.
  2. The planner needs both.
  3. The section writers and the voice writer depend only on the plan, so they fan out concurrently. Interview length barely affects wall time.
- **Narrow agents, not one big prompt.** Each agent has one job, one schema and one model tier. A small, well-specified output validates on the first attempt far more often, which saves money before model choice even matters.
- **The compiler is pure code.** It does not ask a model whether the questions fit in 25 minutes; it does the arithmetic. It also assigns stable IDs and rejects drafts that don't fit.
- **Roles are parsed once.** A job description is turned into competencies the first time a candidate is prepared for it, and every later candidate for that role reuses the result.

---

## The live interview

`realtime/` is a LiveKit Agents worker driving OpenAI's speech-to-speech realtime model.

```mermaid
sequenceDiagram
    participant C as Candidate
    participant LK as LiveKit room
    participant A as Interviewer agent
    participant S as Supervisor
    participant R as Redis checkpoint

    C->>LK: joins (consent already given)
    LK->>A: dispatch job
    A->>C: greeting, format, "ready?"
    C->>A: answers
    A->>R: checkpoint transcript (every turn)
    A->>S: next_topic (only after the candidate spoke)
    S-->>A: next topic, or "not yet"
    A->>C: follow-up / next question
    Note over A,C: candidate speaks → the agent stops immediately
    A->>C: closing line, then finish_interview
    A->>A: persist transcript, queue analysis
```

**Turn-taking was tuned so it feels like talking to a person:**

| Behaviour | How |
| --- | --- |
| Waits for the candidate to finish | Silero VAD with an 0.8 s silence threshold, and endpointing that waits 0.8–6 s depending on how complete the sentence sounds. Slow speakers are not cut off. |
| Stops when interrupted | Barge-in after 0.5 s of candidate speech. The agent yields the floor mid-sentence. |
| Never skips ahead | The `next_topic` tool refuses until the candidate has said something since the last topic, so the model cannot chain questions over silence. |
| Starts on plan | The first topic is issued before the greeting, so the opening question is the planned one rather than something the model improvised from the CV. |
| Never leaves dead air | A silence watch checks in after 20 s of quiet, retries until it is actually heard, and after a model error or reconnect apologises and repeats the question. |
| Asks once | Any tool output makes the realtime model take another turn, which used to repeat the question or say goodbye twice. So `finish_interview` returns nothing, and `show_on_screen` asks for a spoken turn only when the interviewer has not yet replied to the candidate. |
| Moves on without a pause | Each topic arrives with a preview of the next, so the interviewer can acknowledge the answer and ask the next question in one turn; `next_topic` only records the move. A move counts as asked once the interviewer says a question or puts one on screen. If it records a move and stays silent for 2.5 s, or only acknowledges, it is prompted to ask, and it cannot move again until it has. On the pipeline voices the server can see whether a reply contained any words, so a silent move is answered with the question at once. |
| Fails cleanly | A provider error no retry can fix (out of credit, key rejected) ends the interview at once and saves what was said; other errors are retried at a measured pace and reported once. |
| Stays on plan | A supervisor tracks which blueprint topics are covered and how much time is left. The model decides *when* to move on; the supervisor decides *what* comes next. |
| Shows what it is asking | Questions and code snippets are pushed to the candidate's screen over a data channel as they are spoken. |
| Handles people leaving | If the candidate disconnects, a 30 s grace period allows a reconnect. After that, the interview ends through the normal path: drain, persist, report. |

**Durability:** the transcript is checkpointed to Redis after every turn, and the agent persists whatever it has in a shielded `finally`, even when the job is cancelled because the room closed or the worker restarted. If the agent process dies outright, a scheduled reconciler recovers the interview from its last checkpoint.

---

## Analysis

`services/analysis/` runs after the call. Nothing here is latency-sensitive, and the output is read by someone deciding about a person's career, so the model tiers move up.

```mermaid
flowchart LR
    T[(Transcript +<br/>event log)] --> CA1[assess competency]
    T --> CA2[assess competency]
    T --> CAN[assess competency ×N]
    T --> CM[communication]
    T --> GR[knowledge graph]
    CA1 --> N[narrative]
    CA2 --> N
    CAN --> N
    CM --> N
    GR --> N
    N --> CP[compile + verify citations]
    CP --> REP[(Report)]
```

- **No made-up evidence.** Every claim cites transcript spans. The compiler checks each citation against the transcript the model was shown. A span naming a turn that doesn't exist is dropped, and a claim left with no evidence is demoted to "not assessed".
- **Competencies never reached are never sent to a model.** They are known from the blueprint and event log. A model asked to judge an empty transcript will always find something to say.
- **Coverage, not a score.** The candidate list shows how much of the plan was assessed (for example *5/7*), never a grade.
- **Deep re-analysis** is an optional second pass a recruiter can request, stored as a separate report.

---

## Models and cost control

No agent hardcodes a model. Each one names a **tier**, and a tier maps to a model through configuration (`llm/models.py`, overridable with `MODEL_*` env vars).

| Tier | Used for | Default |
| --- | --- | --- |
| `NANO` | One-line classification, yes/no | small, fast model |
| `FAST` | Structured extraction from a document | small model |
| `WRITER` | Anything a human will hear or read verbatim | Claude Sonnet |
| `ANALYST` | Multi-step reasoning over a full transcript | strong reasoning model |
| `REASONING` | Small decisions with outsized leverage (the plan, the final report) | Claude Opus |
| Realtime | The live voice conversation | `gpt-realtime`; without an OpenAI key, `claude-sonnet-5` (`PIPELINE_LLM_MODEL`) with ElevenLabs or local speech |

Without an OpenAI key, the `NANO` and `FAST` tiers fall back to Claude Haiku and `ANALYST` to Claude Sonnet, so preparation and reports keep working on an Anthropic key alone.

- **Every call is budgeted.** A `CostBudget` caps the spend and the call count per preparation and per analysis, and every tier has a hard output-token ceiling.
- **Every call is recorded** in `llm_calls` with tokens, cost, latency, prompt version and status. The Operations page aggregates them by purpose and by prompt version, and flags prompt versions whose failure rate moved.
- **Structured output is validated and repaired.** Invalid JSON is sent back to the model once with the exact validation errors. Transient provider errors are retried with backoff and don't use up a repair attempt.

---

## Reliability and observability

The **Operations** page is the single place to see what is wrong, without reading logs:

- **Keys and services:** live checks that the OpenAI, Anthropic and LiveKit keys are accepted right now. A revoked, expired or out-of-credit key shows here before an interview fails on it.
- **Issues:** every failure is recorded and grouped by kind and message, with a count, the time last seen and a link to the interview. Sources:
  - provider errors, classified as *key rejected* or *out of credit*;
  - invalid model output;
  - unexpected server errors;
  - preparation and analysis failures;
  - recording failures and unreachable storage;
  - interviewer dispatch failures;
  - agent errors and timeouts;
  - candidates who left;
  - camera/mic failures, join timeouts and console errors reported by the browser.
- **Pipeline, broken interviews, agent crashes, model performance and cost by purpose.**

**Underneath:**

- **Idempotency.** Preparation and analysis tasks are idempotent, so a retried Celery task never pays for the same work twice.
- **Reconciler.** A beat task closes out interviews whose live job died, recovering from the transcript checkpoint when one exists.
- **Structured logging.** `structlog` with request IDs. Errors carry context; secrets never reach logs.
- **Issue recording never raises.** It uses its own unpooled connection, so it is safe from the API, the agent and Celery tasks alike.

---

## Security and privacy

- **Sign-in:** Google OAuth for recruiters. Sessions are HTTP-only cookies.
- **Invite links** are bearer tokens for one interview: a link can be reopened until that interview is over, then it is spent. Only a hash is stored. Minting a new link revokes the old one, and links expire.
- **Explicit consent** is required before anything is recorded. The consent text version and a hashed IP are stored with the grant.
- **Rate limits** on joining an interview and on browser issue reports, keyed by a token hash.
- **Opaque errors:** internal errors are never echoed to clients in production, and a candidate route cannot reveal whether an interview exists.
- **Row-level security** is enabled on every table, so Supabase-style data APIs expose nothing by default.
- **Retention:** candidate data is genuinely deleted after the retention period (365 days by default), not just flagged.
- **Audit log** for recruiter actions.

---

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| API | **FastAPI**, Pydantic v2 | Typed request/response models end to end, and async I/O for a backend that mostly waits on providers. |
| Data | **Postgres**, SQLAlchemy 2 (async), Alembic | One relational store for interviews, transcripts, reports, the knowledge graph and the LLM ledger. At one graph per interview, a graph database buys nothing. |
| Jobs | **Celery** + **Redis** | Mature retries, routing (`preparation`, `analysis`, `maintenance` queues) and beat scheduling. |
| Realtime | **LiveKit** + LiveKit Agents | WebRTC rooms, agent dispatch, egress recording, and turn detection built in. |
| Voice model | **OpenAI Realtime** | Native speech-to-speech, so there is no separate STT and TTS hop in the latency path. |
| Text models | **Anthropic Claude**, OpenAI | Chosen per tier. Swappable through config. |
| Frontend | **React 19**, **Vite**, TypeScript | A small, fast single-page app with one shared design system: square, high-contrast, Archivo. |
| Storage | **S3-compatible** (MinIO locally) | Recordings, served through short-lived signed URLs. |
| Tooling | **uv**, ruff, mypy (strict), pytest | Fast installs, one formatter and linter, typed throughout. |

---

## Repository layout

```
backend/
  src/screening/
    api/            FastAPI app, routers (auth, recruiter, candidate), dependencies
    core/           settings, typed errors, logging, security helpers
    db/             SQLAlchemy models and sessions
    domain/         pure logic: interview state machine, supervisor, time budget
    llm/            model gateway, tiers, providers, pricing, prompts
    realtime/       LiveKit agent worker, interviewer, conversation orchestration,
                    voice provider choice (speech.py), local voice, silence
                    watch, and the text interview CLI (make interview)
    schemas/        Pydantic contracts: blueprint, profile, transcript, report
    services/       preparation and analysis pipelines, interviews, issues,
                    provider health, storage, roles, documents, audit
    workers/        Celery app and tasks
  alembic/          migrations
  tests/            unit tests (live provider tests are opt-in)
frontend/
  src/
    console/        recruiter console: candidates, drawer, roles, operations
    candidate/      lobby, device check, consent, live interview
    ui.tsx          shared components (Picker, Modal, ConfirmDialog, …)
    styles.css      design tokens and shared styles
docker-compose.yml  Postgres, Redis, MinIO, API, worker, beat, agent
RUN_LOCAL.md        step-by-step local setup on macOS
```

---

## Running it

The full macOS walkthrough is in **[RUN_LOCAL.md](RUN_LOCAL.md)**. In short:

```bash
cp .env.example .env        # add your OpenAI, Anthropic and LiveKit keys
make migrate                # apply database migrations
make api                    # FastAPI on :8000
make worker                 # Celery worker
make beat                   # Celery scheduler
make agent                  # voice interviewer
make voice-models           # only for the free local voice: downloads Whisper and Kokoro once
cd frontend && npm install && npm run dev   # console on :5173
```

You will also need Postgres, Redis and a LiveKit server running: `livekit-server --dev` works for local use. `docker compose up` runs the whole backend in containers.

### Taking an interview in the terminal

To see how the interviewer behaves (which questions it asks, when it moves on, and every tool decision it makes), take a prepared interview as text. No microphone, LiveKit or OpenAI credit is needed: the interviewer runs on the same brief, tools and supervisor as the voice call, with Claude as the model. It only reads the interview, so the real candidate can still take it afterwards.

```bash
make interview                       # list the interviews you can take
make interview id=<interview id>     # answer the questions yourself; /quit to stop
make interview id=<id> sim=1         # watch a simulated candidate answer from the résumé
make interview id=<id> sim=1 log=run.jsonl   # also save every event as JSON lines
```

Each run ends with a summary: topics asked out of those planned, how many moves needed an extra model round trip, any refused or skipped moves, and any turn where the interviewer said nothing.

---

## Testing and quality gates

```bash
make check      # ruff format --check, ruff, mypy, pytest
```

- **Unit tests** cover:
  - the interview state machine;
  - the supervisor and time budget;
  - blueprint compilation;
  - citation verification;
  - turn-taking guards (the interviewer cannot move on before the candidate speaks);
  - the opening briefing;
  - the report/abandon rule;
  - the transcript checkpoint;
  - the issues tracker.
- **Live tests** (`-m live`) call real providers and are opt-in.
- **Tests never write to the Issues panel.** The suite switches issue recording off.

---

## Known limitations

- **Recording needs LiveKit egress and S3.** `livekit-server --dev` has no egress, so local interviews run without a recording. The Operations page reports this as an issue rather than failing silently.
- **The free local voice needs an Apple silicon Mac** (Whisper runs through MLX) and is slower than the hosted voices. Use it for trying the product, not for real candidates.
- **Live-call cost is only recorded for OpenAI.** The Cost tab leaves out the interview itself on the ElevenLabs and local voices.
- **An interviewer that dies mid-call is replaced only when the candidate reopens the link**, and the new one starts the conversation again from the first topic.
- **No outbound email.** Invitations are composed for the recruiter to send from their own account.
