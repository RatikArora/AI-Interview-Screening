import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  recruiter,
  type Evidence,
  type InterviewDetail,
  type Recordings,
  type Report,
  type Transcript,
  type TranscriptTurn,
} from "../api";
import { Kicker, Rule } from "../ui";

const LEVEL_LABEL: Record<string, string> = {
  strong_evidence: "Strong evidence",
  some_evidence: "Some evidence",
  limited_evidence: "Limited evidence",
  not_demonstrated: "Not demonstrated",
  not_assessed: "Not assessed",
};

// How full the evidence meter reads, out of four. The label alone made every
// row look alike in a list of seven; the bar is what you can scan.
const LEVEL_FILL: Record<string, number> = {
  strong_evidence: 4,
  some_evidence: 3,
  limited_evidence: 2,
  not_demonstrated: 1,
  not_assessed: 0,
};

const clock = (ms: number) => {
  const seconds = Math.floor(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
};

// Durations read as prose here rather than as 0:47, because these sit next to
// "4 sections · 9 questions" and not on a timeline.
const formatSeconds = (seconds: number) =>
  seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;

// Statuses with work still outstanding, and therefore money still to be spent.
// `ready` is absent deliberately: a prepared interview waiting on a candidate
// costs nothing until they join, and polling it forever is just noise.
const UNSETTLED = new Set(["draft", "preparing", "in_progress", "completed"]);

/**
 * Everything about one candidate, on one page.
 *
 * Opens from any row at any stage. Before the interview it shows what was
 * prepared; afterwards the recording, the transcript and the report. The spend
 * and any failure are always here, because "it says analysing and I cannot
 * tell why" was the actual experience this replaces.
 */
export function CandidateDrawer({
  interviewId,
  candidateName,
  onClose,
}: {
  interviewId: string;
  candidateName: string;
  onClose: () => void;
}) {
  const [detail, setDetail] = useState<InterviewDetail | null>(null);
  // Every report this interview has — one standard, and a "deep" one once a
  // recruiter has run it. Kept as a list rather than two separate slots so a
  // future third kind costs nothing here.
  const [reports, setReports] = useState<Report[]>([]);
  const [reportPage, setReportPage] = useState<"standard" | "deep">("standard");
  const [transcript, setTranscript] = useState<Transcript | null>(null);
  const [recordings, setRecordings] = useState<Recordings | null>(null);
  // Distinguishes "the store could not be reached" from "nothing was stored",
  // which used to look identical: an empty section.
  const [recordingsError, setRecordingsError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [deepBusy, setDeepBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [tab, setTab] = useState<"report" | "transcript" | "cost">("report");

  const report = reports.find((r) => (r.kind ?? "standard") === reportPage) ?? null;
  const deepReport = reports.find((r) => r.kind === "deep") ?? null;

  // Cheap, and the only thing that changes while work is outstanding: status,
  // spend, coverage. This is what the timer re-reads.
  const loadDetail = useCallback(
    () => recruiter.detail(interviewId).then(setDetail).catch(() => setDetail(null)),
    [interviewId],
  );

  // Expensive and static once written — a full transcript is the largest
  // response this app has. Re-fetching all three every five seconds alongside
  // the detail meant four requests a tick for three answers that had not
  // changed; they are now re-read only when the stage actually moves.
  const loadArtefacts = useCallback(() => {
    void recruiter.transcript(interviewId).then(setTranscript).catch(() => setTranscript(null));
    void recruiter
      .recordings(interviewId)
      .then((value) => {
        setRecordings(value);
        setRecordingsError(false);
      })
      .catch(() => {
        setRecordings(null);
        setRecordingsError(true);
      });
    void recruiter
      .reports(interviewId)
      .then(setReports)
      .catch(() => setReports([]));
  }, [interviewId]);

  const load = useCallback(() => {
    void loadDetail();
    loadArtefacts();
  }, [loadDetail, loadArtefacts]);

  useEffect(load, [load]);

  // Cost arrives in three waves — preparation, then the live call when the
  // interview is persisted, then analysis — so a drawer that loaded once showed
  // whichever of them had landed by the time it opened. Most often that was
  // preparation alone, which is the smallest of the three.
  //
  // Only polls while the interview genuinely has work outstanding. A null
  // `detail` is NOT that: the loader nulls it on error too, so an expired
  // cookie or a 500 read as "still in progress" and fired requests every five
  // seconds for as long as the drawer stayed open.
  const status = detail?.status ?? null;
  const polling = status !== null && UNSETTLED.has(status);
  useEffect(() => {
    if (!polling) return;
    const id = window.setInterval(() => void loadDetail(), 5000);
    return () => window.clearInterval(id);
  }, [polling, loadDetail]);

  // A stage change is the only thing that can produce a new transcript, report
  // or recording, so it is the only thing that re-reads them.
  const settledOnce = useRef<string | null>(null);
  useEffect(() => {
    if (!status || settledOnce.current === status) return;
    if (settledOnce.current !== null) loadArtefacts();
    settledOnce.current = status;
  }, [status, loadArtefacts]);

  const retry = async (what: "preparation" | "analysis") => {
    setBusy(true);
    setNotice(null);
    try {
      await (what === "preparation"
        ? recruiter.retryPreparation(interviewId)
        : recruiter.retryAnalysis(interviewId));
      setNotice(`${what === "preparation" ? "Preparation" : "Analysis"} re-queued. This takes a minute or two.`);
      load();
    } catch (caught) {
      setNotice(caught instanceof ApiError ? caught.detail : "Could not re-queue that.");
    } finally {
      setBusy(false);
    }
  };

  const failure = detail?.preparation_error ?? detail?.analysis_error ?? null;
  // The action is always one of two calls the backend actually exposes — a
  // stalled interview's message lives on `preparation_error` precisely so it
  // drives this same "preparation" retry (see reconcile_stalled_interviews),
  // since that's the only route back to READY an ABANDONED interview has.
  const failedStep = detail?.preparation_error ? "preparation" : "analysis";
  // The heading is a separate question from the action: "abandoned" is a
  // status a recruiter should see named accurately, not folded into
  // "Preparation failed" just because that's the retry it happens to need.
  const failureHeading =
    detail?.status === "abandoned"
      ? "Interview session lost"
      : failedStep === "preparation"
        ? "Preparation failed"
        : "Analysis failed";
  const failureButtonLabel = detail?.status === "abandoned" ? "Prepare a new attempt" : null;

  // The deep run leaves `interview.status` at ANALYSED throughout — it is not a
  // state transition the way preparation and the standard analysis are, just a
  // second report appearing — so the detail-poll above never notices it landing.
  // This is its own short poll, armed only while a run this session started is
  // in flight, and it stops itself once the deep report actually appears.
  const runDeepAnalysis = async () => {
    setDeepBusy(true);
    setNotice(null);
    try {
      await recruiter.deepAnalyse(interviewId);
      setNotice("Deep re-analysis queued. Several model passes, so expect a few minutes.");
      setReportPage("deep");
    } catch (caught) {
      setNotice(caught instanceof ApiError ? caught.detail : "Could not queue the deep re-analysis.");
      setDeepBusy(false);
    }
  };

  useEffect(() => {
    if (!deepBusy) return;
    const id = window.setInterval(() => {
      void recruiter
        .reports(interviewId)
        .then((next) => {
          setReports(next);
          if (next.some((r) => r.kind === "deep")) setDeepBusy(false);
        })
        .catch(() => undefined);
    }, 5000);
    return () => window.clearInterval(id);
  }, [deepBusy, interviewId]);

  return (
    <div
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        background: "color-mix(in srgb,#141312 55%,transparent)",
        display: "flex",
        justifyContent: "flex-end",
        zIndex: 10,
      }}
    >
      <div
        onClick={(event) => event.stopPropagation()}
        style={{
          background: "var(--bg)",
          borderLeft: "2px solid var(--line-strong)",
          // Wider than it was: the report reads in two columns now, and at
          // 820px the competency rows and their evidence meters collided.
          width: "min(1160px, 100%)",
          overflow: "auto",
          padding: "34px 38px",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
          <div>
            <Kicker style={{ marginBottom: 6 }}>{detail?.role_title ?? "Candidate"}</Kicker>
            <h2 style={{ fontSize: 28, letterSpacing: "-.02em", margin: 0 }}>{candidateName}</h2>
          </div>
          <button onClick={onClose} className="btn btn-ghost" style={{ fontSize: 13 }}>
            Close
          </button>
        </div>

        {detail && (
          <>
            <Rule style={{ margin: "22px 0 18px" }} />
            <div style={{ display: "flex", gap: 36, flexWrap: "wrap" }}>
              {/* The raw status is shown for every stage except one. "completed"
                  means the interview completed, not the work — analysis is
                  queued at that moment and still running, and a recruiter
                  reading the word "completed" reasonably concludes otherwise. */}
              <Stat
                label="Stage"
                value={
                  detail.status === "completed"
                    ? detail.analysis_error
                      ? "analysis failed"
                      : "analysing"
                    : detail.status.replace(/_/g, " ")
                }
              />
              <Stat label="Planned" value={`${detail.sections} sections · ${detail.questions} questions`} />
              <Stat
                label="Spoken"
                value={transcript?.turns.length ? `${transcript.turns.length} turns` : "—"}
              />
              <Stat label="Cost" value={`$${detail.spend.total_usd.toFixed(3)}`} />
              {detail.competencies_total > 0 && (
                <Stat
                  label="Covers"
                  value={`${detail.competencies_covered}/${detail.competencies_total} competencies`}
                />
              )}
              {detail.attention.focus_lost_count > 0 && (
                <Stat
                  label="Left the tab"
                  value={`${detail.attention.focus_lost_count}× · ${formatSeconds(
                    detail.attention.focus_lost_seconds,
                  )}`}
                />
              )}
              {detail.attention.longest_pause_seconds > 0 && (
                <Stat
                  label="Longest think"
                  value={formatSeconds(detail.attention.longest_pause_seconds)}
                />
              )}
            </div>

            {detail.attention.focus_lost_count > 0 && (
              <div
                style={{
                  marginTop: 16,
                  fontSize: 13,
                  color: "var(--muted)",
                  lineHeight: 1.55,
                  textWrap: "pretty",
                }}
              >
                They switched away from the interview tab{" "}
                <strong style={{ color: "var(--ink)" }}>
                  {detail.attention.focus_lost_count} time
                  {detail.attention.focus_lost_count === 1 ? "" : "s"}
                </strong>
                . We record that it happened and for how long, never what they switched to — a
                notification, a second monitor and a search look identical from here. Read it
                against the transcript rather than on its own.
              </div>
            )}

            {detail.competencies_uncovered.length > 0 && (
              <div
                style={{
                  marginTop: 16,
                  fontSize: 13,
                  color: "var(--muted)",
                  lineHeight: 1.55,
                  textWrap: "pretty",
                }}
              >
                No question targets{" "}
                <strong style={{ color: "var(--ink)" }}>
                  {detail.competencies_uncovered.join(", ")}
                </strong>
                . The report will say &ldquo;not assessed&rdquo; for {detail.competencies_uncovered.length === 1 ? "it" : "them"} — either that is
                fine for a screen, or the role has more competencies than {detail.scheduled_minutes} minutes can settle.
              </div>
            )}
          </>
        )}

        {failure && (
          <div
            style={{
              marginTop: 20,
              border: "1px solid var(--accent)",
              padding: "16px 18px",
            }}
          >
            <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6 }}>{failureHeading}</div>
            {/* The exact exception, not a euphemism. Retrying blind is how the
                same failure gets billed twice. */}
            <pre
              style={{
                margin: "0 0 12px",
                whiteSpace: "pre-wrap",
                fontSize: 12.5,
                lineHeight: 1.55,
                fontFamily: "ui-monospace,Menlo,monospace",
                color: "var(--muted)",
              }}
            >
              {failure}
            </pre>
            <button
              onClick={() => void retry(failedStep)}
              disabled={busy}
              className="btn btn-primary"
              style={{ fontSize: 13 }}
            >
              {busy ? "Re-queueing…" : (failureButtonLabel ?? `Retry ${failedStep}`)}
            </button>
          </div>
        )}

        {notice && (
          <div style={{ marginTop: 14, fontSize: 13, color: "var(--muted)" }}>{notice}</div>
        )}

        {recordingsError && (
          <>
            <Section title="Recording" />
            <p style={{ fontSize: 14, color: "var(--muted)", textWrap: "pretty" }}>
              Recordings could not be loaded: the storage service is unreachable. The transcript
              below is unaffected. Try again once storage is back up.
            </p>
          </>
        )}

        {(transcript?.turns.length ?? 0) > 0 && recordings?.segments.length === 0 && (
          <>
            <Section title="Recording" />
            <p style={{ fontSize: 14, color: "var(--muted)", textWrap: "pretty" }}>
              No video was stored for this interview. Recording is uploaded by LiveKit directly to
              the object store, so it only lands once <code>STORAGE_ENDPOINT_URL</code> points at a
              bucket reachable from the internet — a MinIO running on this laptop is not. The
              transcript below is complete either way.
            </p>
          </>
        )}

        {recordings && recordings.segments.length > 0 && (
          <>
            <Section title="Recording" />
            {recordings.segments.map((segment, index) => (
              <video
                key={segment.key}
                src={segment.url}
                controls
                style={{
                  width: "100%",
                  marginBottom: 12,
                  background: "var(--surface)",
                  border: "1px solid var(--line)",
                }}
                aria-label={`Interview recording part ${index + 1}`}
              />
            ))}
            <div style={{ fontSize: 12, color: "var(--muted)" }}>
              Links expire in {Math.round(recordings.expires_in_seconds / 60)} minutes.
            </div>
          </>
        )}

        <div style={{ display: "flex", gap: 8, marginTop: 28 }}>
          {(["report", "transcript", "cost"] as const).map((name) => (
            <button
              key={name}
              onClick={() => setTab(name)}
              className={tab === name ? "btn btn-primary" : "btn btn-secondary"}
              style={{ fontSize: 12, padding: "7px 12px", textTransform: "capitalize" }}
            >
              {name}
            </button>
          ))}
        </div>

        {tab === "report" && (
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginTop: 22,
              flexWrap: "wrap",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", gap: 6 }}>
              {(["standard", "deep"] as const).map((page) => (
                <button
                  key={page}
                  onClick={() => setReportPage(page)}
                  className={reportPage === page ? "btn btn-primary" : "btn btn-secondary"}
                  style={{ fontSize: 12, padding: "6px 11px" }}
                >
                  {page === "standard" ? "Standard" : "Deep"}
                </button>
              ))}
            </div>
            {/* Offered once the standard report exists, regardless of which page is
                open — this is the one place in the drawer that starts a second,
                orchestrated pass rather than re-running the automatic one. */}
            {reports.some((r) => (r.kind ?? "standard") === "standard") && (
              <button
                onClick={() => void runDeepAnalysis()}
                disabled={deepBusy}
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: "6px 11px" }}
                title="Every finding re-checked against the transcript, on a stronger model, with a coverage-driven plan for what to ask next round."
              >
                {deepBusy
                  ? "Deep analysis running…"
                  : deepReport
                    ? "Re-run deep analysis"
                    : "Run deep analysis"}
              </button>
            )}
          </div>
        )}

        {tab === "report" &&
          (report ? (
            <>
              {/* The finding, at the size of a finding. It used to be a 16px
                  paragraph under a heading, indistinguishable from the six
                  sections beneath it — so the one sentence a recruiter most
                  needs read like a footnote. */}
              <Kicker style={{ display: "block", margin: "22px 0 12px" }}>Read this first</Kicker>
              <Summary text={report.executive_summary} />

              {transcript && transcript.turns.length > 0 && (
                <TalkBalance turns={transcript.turns} />
              )}

              <div className="report-body" style={{ display: "grid", gap: 34, marginTop: 10 }}>
                <div>
                  <Section title="Competencies" />
                  {report.competencies.map((competency) => (
                    <div
                      key={competency.competency_id}
                      style={{
                        display: "grid",
                        gridTemplateColumns: "minmax(0,1fr) auto",
                        gap: 20,
                        alignItems: "start",
                        padding: "14px 0",
                        borderBottom: "1px solid var(--line)",
                      }}
                    >
                      <div>
                        <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 4 }}>
                          {competency.competency_name}
                        </div>
                        <div
                          style={{
                            fontSize: 13,
                            lineHeight: 1.55,
                            color: "var(--muted)",
                            textWrap: "pretty",
                          }}
                        >
                          {competency.summary}
                        </div>
                        {/* Two quotes, not five. The rest are in the transcript
                            tab, in order, with everything around them — which
                            is where you go when two are not enough. */}
                        {/* Index in the key because the analyst can, and does,
                            cite the same turn twice for one competency — a bare
                            turn_id then collides and React drops a quote. */}
                        {competency.evidence.slice(0, 2).map((span, i) => (
                          <Quote key={`${span.turn_id}-${i}`} span={span} />
                        ))}
                        {competency.evidence.length > 2 && (
                          <button
                            onClick={() => setTab("transcript")}
                            className="btn btn-ghost"
                            style={{ fontSize: 12, padding: "6px 0", marginTop: 2 }}
                          >
                            {competency.evidence.length - 2} more in the transcript
                          </button>
                        )}
                      </div>
                      <EvidenceMeter level={competency.level} />
                    </div>
                  ))}
                  {/* No "what this interview did not settle" section. It listed
                      `reason` alone, with no competency name, for competencies
                      already shown above marked "Not assessed" and carrying the
                      same sentence — so it rendered as two identical nameless
                      lines saying "No answered question in this interview
                      covered it." Duplication with less information than the
                      thing it duplicated. */}
                </div>

                <div>
                  {report.highlights.length > 0 && <Section title="Worth thirty seconds" />}
                  {report.highlights.map((highlight) => (
                    <div
                      key={highlight.headline}
                      style={{ padding: "14px 0", borderBottom: "1px solid var(--line)" }}
                    >
                      <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>
                        {highlight.headline}
                      </div>
                      <div
                        style={{
                          fontSize: 13,
                          lineHeight: 1.55,
                          color: "var(--muted)",
                          textWrap: "pretty",
                        }}
                      >
                        {highlight.why_it_matters}
                      </div>
                      {highlight.evidence.map((span, i) => (
                        <Quote key={`${span.turn_id}-${i}`} span={span} />
                      ))}
                    </div>
                  ))}

                  {report.recommended_probes.length > 0 && <Section title="Ask next round" />}
                  {report.recommended_probes.map((probe, index) => (
                    <div
                      key={probe}
                      style={{
                        display: "grid",
                        gridTemplateColumns: "22px 1fr",
                        gap: 12,
                        padding: "12px 0",
                        borderBottom: "1px solid var(--line)",
                      }}
                    >
                      <span style={{ fontSize: 11, color: "var(--muted)", paddingTop: 3 }}>
                        {String(index + 1).padStart(2, "0")}
                      </span>
                      <span style={{ fontSize: 13, lineHeight: 1.55, textWrap: "pretty" }}>
                        {probe}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </>
          ) : reportPage === "deep" ? (
            <>
              <Section title="Deep re-analysis" />
              {deepBusy ? (
                <Analysing
                  busy
                  onRerun={() => void runDeepAnalysis()}
                  label="Running the deep re-analysis"
                  detail="Every finding is being re-checked against the transcript on a stronger model, alongside a coverage-driven plan for what to ask next round. This runs several model passes, so give it a few minutes."
                />
              ) : (
                <p style={{ fontSize: 14, color: "var(--muted)", textWrap: "pretty" }}>
                  Not run yet. Unlike the standard report, this one is never automatic — press "Run
                  deep analysis" above once you want it.
                </p>
              )}
            </>
          ) : (
            <>
              <Section title="Report" />
              {/* Three different situations used to share one sentence and a
                  button. "No report yet" while the analysis was actually
                  running read as nothing happening, and the button next to it
                  invited a recruiter to start a second run of a job already in
                  flight. They are now told apart. */}
              {failure ? (
                <p style={{ fontSize: 14, color: "var(--muted)", textWrap: "pretty" }}>
                  No report — the analysis run above did not finish.
                </p>
              ) : detail?.status === "completed" ? (
                <Analysing busy={busy} onRerun={() => void retry("analysis")} />
              ) : (
                <p style={{ fontSize: 14, color: "var(--muted)", textWrap: "pretty" }}>
                  No report yet. One is written automatically once the interview ends.
                </p>
              )}
            </>
          ))}

        {tab === "transcript" && (
          <>
            <Section title={`Transcript — ${transcript?.turns.length ?? 0} turns`} />
            {(transcript?.turns.length ?? 0) === 0 && (
              <p style={{ fontSize: 14, color: "var(--muted)" }}>
                Nothing recorded yet. The transcript appears once the interview ends.
              </p>
            )}
            {transcript?.turns.map((turn) => (
              <div
                key={turn.id}
                style={{ padding: "10px 0", borderBottom: "1px solid var(--line)" }}
              >
                <div
                  style={{
                    fontSize: 10,
                    letterSpacing: ".14em",
                    textTransform: "uppercase",
                    color: turn.speaker === "candidate" ? "var(--accent)" : "var(--muted)",
                    marginBottom: 3,
                  }}
                >
                  {turn.speaker} &middot; {turn.kind.replace(/_/g, " ")} &middot; {clock(turn.start_ms)}
                </div>
                <div style={{ fontSize: 14, lineHeight: 1.6, textWrap: "pretty" }}>{turn.text}</div>
              </div>
            ))}
          </>
        )}

        {tab === "cost" && detail && (
          <>
            <Section
              title={`$${detail.spend.total_usd.toFixed(4)} over ${detail.spend.calls} model calls`}
            />
            {detail.spend.by_purpose.map((line) => {
              // The conversation itself, which is normally larger than every
              // preparation and analysis call put together and used not to
              // appear here at all. Marked so nobody reads the total as though
              // preparation were the expensive part.
              const live = line.purpose === "live_interview";
              return (
                <div
                  key={line.purpose}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    gap: 16,
                    padding: "9px 0",
                    borderBottom: "1px solid var(--line)",
                    fontSize: 13,
                    fontWeight: live ? 600 : 400,
                  }}
                >
                  <span>
                    {live ? "live interview — speech, both directions" : line.purpose.replace(/_/g, " ")}
                  </span>
                  <span
                    style={{
                      color: live ? "var(--ink)" : "var(--muted)",
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {line.calls}× &middot; ${line.cost_usd.toFixed(4)}
                  </span>
                </div>
              );
            })}
            {detail.spend.calls > 0 &&
              !detail.spend.by_purpose.some((line) => line.purpose === "live_interview") && (
                <p
                  style={{
                    fontSize: 13,
                    color: "var(--muted)",
                    lineHeight: 1.55,
                    marginTop: 14,
                    textWrap: "pretty",
                  }}
                >
                  Preparation and analysis only. The live conversation is billed when the interview
                  is stored, so it appears here once the call has finished — for interviews
                  conducted before this was recorded, it is missing rather than zero.
                </p>
              )}
            {detail.spend.calls === 0 && (
              <p style={{ fontSize: 14, color: "var(--muted)" }}>Nothing spent on this one yet.</p>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/**
 * The analysis is running right now.
 *
 * A recruiter opening a just-finished interview used to read "No report yet",
 * which is what the screen also says before the interview has happened at all —
 * so the one state where work is actively under way looked identical to the one
 * where nothing is. Analysis is queued the instant the transcript commits, so if
 * this is on screen there is a job in flight; saying which passes it is making
 * is the difference between waiting and wondering whether to click something.
 *
 * The steps are the real pipeline stages, in order, but they are NOT live —
 * nothing reports which one is running. They are here to set the expectation
 * that several model passes take a couple of minutes, not to claim progress the
 * backend never sent. Per-step progress would need the worker to publish it.
 */
function Analysing({
  busy,
  onRerun,
  label = "Analysing the conversation",
  detail = "The transcript is saved and readable now — it is on the tab above. The report takes a couple of minutes, and this page updates itself when it lands.",
  steps = [
    "Reading the transcript",
    "Assessing each competency against what was said",
    "Profiling how the candidate communicates",
    "Writing the summary and the questions for next round",
  ],
}: {
  busy: boolean;
  onRerun: () => void;
  label?: string;
  detail?: string;
  steps?: string[];
}) {
  return (
    <div>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 4 }}>
        <span
          aria-hidden
          style={{
            width: 8,
            height: 8,
            borderRadius: "50%",
            background: "var(--accent)",
            animation: "recdot 1.4s ease-in-out infinite",
            flex: "none",
          }}
        />
        <span style={{ fontSize: 15, fontWeight: 600 }}>{label}</span>
      </div>
      <p
        role="status"
        aria-live="polite"
        style={{ fontSize: 13, color: "var(--muted)", textWrap: "pretty", margin: "0 0 16px" }}
      >
        {detail}
      </p>
      <ol style={{ margin: 0, padding: 0, listStyle: "none" }}>
        {steps.map((step) => (
          <li
            key={step}
            style={{
              fontSize: 13,
              color: "var(--muted)",
              padding: "6px 0 6px 16px",
              borderLeft: "2px solid var(--line-strong)",
              marginLeft: 3,
            }}
          >
            {step}
          </li>
        ))}
      </ol>
      <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 16, textWrap: "pretty" }}>
        Still here after several minutes? The run may have been lost rather than failed — a lost
        one leaves no error to show.
      </div>
      <button
        onClick={onRerun}
        disabled={busy}
        className="btn btn-secondary"
        style={{ fontSize: 13, marginTop: 8 }}
      >
        {busy ? "Starting…" : "Run the analysis again"}
      </button>
    </div>
  );
}

/**
 * Who did the talking.
 *
 * This replaced a bar-per-turn chart of the whole conversation, which looked
 * like data and answered nothing — eighty two-pixel ticks a recruiter had to
 * squint at to learn something no number in it ever stated.
 *
 * The number that actually decides whether an interview worked is the share of
 * words the candidate spoke. An interviewer who out-talks their candidate has
 * not run an interview, and no amount of competency prose further down the page
 * makes that recoverable. Everything here is one line and reads at a glance.
 */
function TalkBalance({ turns }: { turns: TranscriptTurn[] }) {
  const words = (t: TranscriptTurn) => {
    const trimmed = t.text.trim();
    return trimmed ? trimmed.split(/\s+/).length : 0;
  };
  const candidateTurns = turns.filter((t) => t.speaker === "candidate");
  const spoken = candidateTurns.reduce((sum, t) => sum + words(t), 0);
  const total = turns.reduce((sum, t) => sum + words(t), 0);
  if (!total) return null;

  const share = Math.round((spoken / total) * 100);
  const longest = candidateTurns.reduce(
    (best, t) => (words(t) > words(best) ? t : best),
    candidateTurns[0] ?? turns[0]!,
  );
  const thin = candidateTurns.filter((t) => words(t) < 10).length;
  // Below about a third, the interviewer was doing the talking. Said plainly
  // rather than left for the reader to work out from a percentage.
  const lopsided = share < 34;

  return (
    <div style={{ padding: "20px 0 4px" }}>
      <Kicker style={{ display: "block", marginBottom: 12 }}>Who did the talking</Kicker>
      <div style={{ display: "flex", height: 10, marginBottom: 10 }}>
        <div
          title={`Candidate — ${spoken.toLocaleString()} words`}
          style={{ flex: share, background: "var(--accent)", opacity: 0.8 }}
        />
        <div
          title={`Interviewer — ${(total - spoken).toLocaleString()} words`}
          style={{ flex: Math.max(100 - share, 0), background: "var(--ink)", opacity: 0.16 }}
        />
      </div>
      <div style={{ display: "flex", gap: 28, flexWrap: "wrap", fontSize: 13 }}>
        <span style={{ fontWeight: 600, color: lopsided ? "var(--accent)" : "var(--ink)" }}>
          Candidate spoke {share}% of the words
        </span>
        <span style={{ color: "var(--muted)" }}>
          Longest answer {words(longest)} words, at {clock(longest.start_ms)}
        </span>
        {thin > 0 && (
          <span style={{ color: "var(--muted)" }}>
            {thin} answer{thin === 1 ? "" : "s"} under ten words
          </span>
        )}
      </div>
      {lopsided && (
        <div
          style={{
            fontSize: 13,
            color: "var(--muted)",
            marginTop: 8,
            maxWidth: "70ch",
            textWrap: "pretty",
          }}
        >
          The interviewer did most of the talking, so there is less here to judge than the length
          of the call suggests. Worth reading the transcript before drawing anything from the
          competencies below.
        </div>
      )}
    </div>
  );
}

/**
 * The verdict, then the reasoning.
 *
 * `executive_summary` is one paragraph of about a hundred and fifty words, and
 * setting the whole thing in display type — which is what I did first — turns a
 * wall of text into a bigger wall of text. The first sentence is reliably the
 * finding ("a short interview that surfaced product behaviour but very little
 * implementation reasoning"); everything after it is the evidence for that
 * finding, and belongs at reading size.
 */
function Summary({ text }: { text: string }) {
  const cut = text.search(/(?<=[.!?])\s/);
  const lead = cut === -1 ? text : text.slice(0, cut);
  const rest = cut === -1 ? "" : text.slice(cut).trim();

  return (
    <div style={{ marginBottom: 22 }}>
      <p
        style={{
          fontSize: 23,
          lineHeight: 1.32,
          letterSpacing: "-.015em",
          margin: 0,
          maxWidth: "40ch",
          textWrap: "pretty",
        }}
      >
        {lead}
      </p>
      {rest && (
        <p
          style={{
            fontSize: 14,
            lineHeight: 1.65,
            color: "var(--muted)",
            margin: "12px 0 0",
            maxWidth: "80ch",
            textWrap: "pretty",
          }}
        >
          {rest}
        </p>
      )}
    </div>
  );
}

/** Four segments, filled by level. Scannable down a column of seven in a way a
 *  right-aligned "Limited evidence" never was. */
function EvidenceMeter({ level }: { level: string }) {
  const filled = LEVEL_FILL[level] ?? 0;
  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 6 }}>
      <span
        style={{
          fontSize: 11,
          letterSpacing: ".1em",
          textTransform: "uppercase",
          whiteSpace: "nowrap",
          color: filled ? "var(--ink)" : "var(--muted)",
        }}
      >
        {LEVEL_LABEL[level] ?? level}
      </span>
      <div style={{ display: "flex", gap: 3 }}>
        {[0, 1, 2, 3].map((i) => (
          <div
            key={i}
            style={{
              width: 16,
              height: 6,
              background: i < filled ? "var(--ink)" : "var(--faint)",
              opacity: i < filled ? 0.85 : 1,
            }}
          />
        ))}
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div
        style={{
          fontSize: 10,
          letterSpacing: ".14em",
          textTransform: "uppercase",
          color: "var(--muted)",
          marginBottom: 4,
        }}
      >
        {label}
      </div>
      <div style={{ fontSize: 18 }}>{value}</div>
    </div>
  );
}

function Section({ title }: { title: string }) {
  return (
    <Kicker
      style={{
        margin: "28px 0 12px",
        paddingBottom: 10,
        borderBottom: "2px solid var(--line-strong)",
      }}
    >
      {title}
    </Kicker>
  );
}

function Quote({ span }: { span: Evidence }) {
  return (
    <blockquote
      style={{
        margin: "10px 0 0",
        paddingLeft: 12,
        borderLeft: "2px solid var(--line-strong)",
        fontSize: 13.5,
        lineHeight: 1.6,
        color: "var(--muted)",
      }}
    >
      &ldquo;{span.quote}&rdquo;
      <span style={{ fontVariantNumeric: "tabular-nums", opacity: 0.7 }}>
        {" "}
        &mdash; {clock(span.start_ms)}
      </span>
    </blockquote>
  );
}
