import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  recruiter,
  type IssueGroup,
  type ProviderStatus,
  type LLMErrorRow,
  type ModelStat,
  type OpsOverview,
} from "../api";
import { Kicker } from "../ui";

const WINDOWS = [
  { label: "24h", days: 1 },
  { label: "7d", days: 7 },
  { label: "30d", days: 30 },
  { label: "90d", days: 90 },
] as const;

// Retrying this much means the model is failing its output schema and being
// asked again — it is the earliest visible sign of a bad prompt version, and
// it costs real money every time, so it is worth shouting about.
const RETRY_ALARM = 1.5;

// Stages that mean work is in flight. A pile-up here is the thing worth seeing
// first, so they are shown even at zero; terminal stages are hidden when empty.
const ACTIVE = new Set(["draft", "preparing", "ready", "in_progress", "completed"]);

const seconds = (ms: number) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`);
const money = (usd: number) => `$${usd.toFixed(usd < 1 ? 4 : 2)}`;

export function Ops() {
  const [days, setDays] = useState(7);
  const [data, setData] = useState<OpsOverview | null>(null);
  const [llmErrors, setLlmErrors] = useState<LLMErrorRow[]>([]);
  const [issues, setIssues] = useState<IssueGroup[]>([]);
  const [providers, setProviders] = useState<ProviderStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showErrors, setShowErrors] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [overview, errors, issueGroups, health] = await Promise.all([
        recruiter.ops(days),
        recruiter.opsLlmErrors(days),
        recruiter.opsIssues(days),
        // Cached server-side for five minutes, so polling this is cheap.
        recruiter.opsProviders().catch(() => null),
      ]);
      setData(overview);
      setLlmErrors(errors);
      setIssues(issueGroups);
      if (health) setProviders(health);
      setError(null);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.detail : "Could not load operations data.");
    }
  }, [days]);

  useEffect(() => {
    void refresh();
    // Ten seconds while the tab is in front, nothing at all while it is not.
    // These are aggregate queries against a shared database and nobody is
    // reading a hidden tab.
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, 10_000);
    return () => window.clearInterval(id);
  }, [refresh]);

  const errorRate = data && data.llm_calls > 0 ? (data.llm_errors / data.llm_calls) * 100 : 0;
  const suspect = (data?.models ?? []).filter(
    (row) => row.errors > 0 || row.avg_attempts >= RETRY_ALARM,
  );

  return (
    <div style={{ flex: 1, minHeight: 0, overflow: "auto", padding: "30px 32px" }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "flex-end",
          marginBottom: 26,
        }}
      >
        <div>
          <Kicker style={{ marginBottom: 6 }}>Operations</Kicker>
          <h2 style={{ fontSize: 28, letterSpacing: "-.02em", margin: 0 }}>
            {data ? `${data.llm_calls} model call${data.llm_calls === 1 ? "" : "s"}` : "Loading…"}
          </h2>
        </div>
        <div style={{ display: "flex", gap: 4 }}>
          {WINDOWS.map((window_) => (
            <button
              key={window_.days}
              onClick={() => setDays(window_.days)}
              className="btn btn-ghost"
              style={{
                fontSize: 12,
                padding: "5px 10px",
                color: days === window_.days ? "var(--ink)" : "var(--muted)",
                fontWeight: days === window_.days ? 600 : 400,
                borderBottom: days === window_.days ? "2px solid var(--ink)" : "2px solid transparent",
              }}
            >
              {window_.label}
            </button>
          ))}
        </div>
      </div>

      {error && <div style={{ marginBottom: 18, fontSize: 13, color: "var(--accent)" }}>{error}</div>}

      {data && (
        <>
          <div style={{ display: "flex", gap: 34, marginBottom: 30, flexWrap: "wrap" }}>
            <Metric label="Spend" value={money(data.total_cost_usd)} />
            <Metric
              label="Failed calls"
              value={`${data.llm_errors} (${errorRate.toFixed(1)}%)`}
              alarm={data.llm_errors > 0}
            />
            <Metric
              label="Broken interviews"
              value={String(data.failures.length)}
              alarm={data.failures.length > 0}
            />
            <Metric
              label="Agent crashes"
              value={String(data.crashes.length)}
              alarm={data.crashes.length > 0}
            />
            <Metric
              label="Prompt versions to check"
              value={String(suspect.length)}
              alarm={suspect.length > 0}
            />
          </div>

          <Section title="Keys and services">
            <ProviderStrip rows={providers} />
          </Section>

          <Section title={`Issues (${issues.length})`}>
            <IssueList rows={issues} />
          </Section>

          <Section title="Pipeline">
            <div style={{ display: "flex", gap: 28, flexWrap: "wrap", paddingTop: 14 }}>
              {data.pipeline
                .filter((stage) => stage.count > 0 || ACTIVE.has(stage.status))
                .map((stage) => (
                  <div key={stage.status}>
                    <div style={{ fontSize: 22, letterSpacing: "-.02em" }}>{stage.count}</div>
                    <div style={{ fontSize: 12, color: "var(--muted)" }}>{stage.label}</div>
                  </div>
                ))}
            </div>
          </Section>

          <Section title={`Broken (${data.failures.length})`}>
            {data.failures.length === 0 ? (
              <Empty>Nothing failed in this window.</Empty>
            ) : (
              data.failures.map((failure) => (
                <div
                  key={`${failure.interview_id}-${failure.kind}`}
                  style={{ padding: "12px 0", borderBottom: "1px solid var(--line)" }}
                >
                  <div style={{ display: "flex", gap: 10, alignItems: "baseline" }}>
                    <span
                      style={{
                        fontSize: 10,
                        letterSpacing: ".12em",
                        textTransform: "uppercase",
                        color: "var(--accent)",
                        flex: "none",
                      }}
                    >
                      {failure.kind}
                    </span>
                    <span style={{ fontSize: 14, fontWeight: 600 }}>{failure.candidate_name}</span>
                    <span style={{ fontSize: 12, color: "var(--muted)" }}>{failure.role_title}</span>
                    <span style={{ fontSize: 12, color: "var(--muted)", marginLeft: "auto" }}>
                      {new Date(failure.at).toLocaleString()}
                    </span>
                  </div>
                  <div
                    style={{
                      fontSize: 13,
                      color: "var(--muted)",
                      marginTop: 4,
                      lineHeight: 1.5,
                      textWrap: "pretty",
                    }}
                  >
                    {failure.error}
                  </div>
                </div>
              ))
            )}
          </Section>

          <Section title={`Agent crashes (${data.crashes.length})`}>
            {data.crashes.length === 0 ? (
              <Empty>
                No live interview job crashed in this window. These are captured from the agent
                itself, so a crash appears here rather than only in the server log.
              </Empty>
            ) : (
              data.crashes.map((crash, index) => (
                <div
                  key={`${crash.interview_id}-${crash.at}-${index}`}
                  style={{ padding: "12px 0", borderBottom: "1px solid var(--line)" }}
                >
                  <div style={{ display: "flex", gap: 10, alignItems: "baseline" }}>
                    <span
                      style={{
                        fontSize: 10,
                        letterSpacing: ".12em",
                        textTransform: "uppercase",
                        color: "var(--accent)",
                        flex: "none",
                      }}
                    >
                      {crash.error_type}
                    </span>
                    <span style={{ fontSize: 14, fontWeight: 600 }}>{crash.candidate_name}</span>
                    <span style={{ fontSize: 12, color: "var(--muted)" }}>during {crash.phase}</span>
                    <span style={{ fontSize: 12, color: "var(--muted)", marginLeft: "auto" }}>
                      {new Date(crash.at).toLocaleString()}
                    </span>
                  </div>
                  <pre
                    style={{
                      fontSize: 12,
                      margin: "5px 0 0",
                      whiteSpace: "pre-wrap",
                      wordBreak: "break-word",
                      color: "var(--muted)",
                      fontFamily: "inherit",
                    }}
                  >
                    {crash.error}
                  </pre>
                </div>
              ))
            )}
          </Section>

          <Section title="Model and prompt performance">
            {data.models.length === 0 ? (
              <Empty>No model calls in this window.</Empty>
            ) : (
              <ModelTable rows={data.models} />
            )}
          </Section>

          <Section title="Cost by purpose">
            {data.cost_by_purpose.length === 0 ? (
              <Empty>Nothing spent in this window.</Empty>
            ) : (
              data.cost_by_purpose.map((slice) => {
                const share = data.total_cost_usd > 0 ? (slice.cost_usd / data.total_cost_usd) * 100 : 0;
                return (
                  <div
                    key={slice.key}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 14,
                      padding: "9px 0",
                      borderBottom: "1px solid var(--line)",
                      fontSize: 13,
                    }}
                  >
                    <span style={{ width: 190, flex: "none" }}>{slice.key}</span>
                    <span
                      style={{
                        height: 6,
                        width: `${Math.max(share, 0.6)}%`,
                        background: "var(--ink)",
                        flex: "none",
                      }}
                    />
                    <span style={{ marginLeft: "auto", color: "var(--muted)", flex: "none" }}>
                      {slice.calls} call{slice.calls === 1 ? "" : "s"}
                    </span>
                    <span style={{ width: 84, textAlign: "right", flex: "none" }}>
                      {money(slice.cost_usd)}
                    </span>
                  </div>
                );
              })
            )}
          </Section>

          <Section title={`Provider errors (${llmErrors.length})`}>
            {llmErrors.length === 0 ? (
              <Empty>No provider call failed in this window.</Empty>
            ) : (
              <>
                <button
                  onClick={() => setShowErrors(!showErrors)}
                  className="btn btn-ghost"
                  style={{ fontSize: 12, padding: "10px 0" }}
                >
                  {showErrors ? "Hide" : "Show"} the actual errors
                </button>
                {showErrors &&
                  llmErrors.map((row, index) => (
                    <div
                      key={`${row.at}-${index}`}
                      style={{ padding: "10px 0", borderBottom: "1px solid var(--line)" }}
                    >
                      <div style={{ fontSize: 12, color: "var(--muted)" }}>
                        {row.purpose} &middot; {row.model} &middot; {row.prompt_version} &middot;{" "}
                        {row.attempts} attempt{row.attempts === 1 ? "" : "s"} &middot;{" "}
                        {new Date(row.at).toLocaleString()}
                      </div>
                      <pre
                        style={{
                          fontSize: 12,
                          margin: "5px 0 0",
                          whiteSpace: "pre-wrap",
                          wordBreak: "break-word",
                          color: "var(--accent)",
                          fontFamily: "inherit",
                        }}
                      >
                        {row.error}
                      </pre>
                    </div>
                  ))}
              </>
            )}
          </Section>
        </>
      )}
    </div>
  );
}

function ModelTable({ rows }: { rows: ModelStat[] }) {
  const columns = "minmax(140px,1fr) minmax(120px,1fr) 110px 60px 54px 70px 70px 62px 76px";
  return (
    <div style={{ overflowX: "auto" }}>
      <div style={{ minWidth: 860 }}>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: columns,
            gap: 12,
            padding: "12px 0 8px",
            borderBottom: "2px solid var(--line-strong)",
            fontSize: 10,
            letterSpacing: ".12em",
            textTransform: "uppercase",
            color: "var(--muted)",
          }}
        >
          <span>Model</span>
          <span>Purpose</span>
          <span>Prompt</span>
          <span style={{ textAlign: "right" }}>Calls</span>
          <span style={{ textAlign: "right" }}>Err</span>
          <span style={{ textAlign: "right" }}>p50</span>
          <span style={{ textAlign: "right" }}>p95</span>
          <span style={{ textAlign: "right" }}>Tries</span>
          <span style={{ textAlign: "right" }}>Cost</span>
        </div>
        {rows.map((row) => {
          const noisy = row.errors > 0 || row.avg_attempts >= RETRY_ALARM;
          return (
            <div
              key={`${row.model}-${row.purpose}-${row.prompt_version}`}
              style={{
                display: "grid",
                gridTemplateColumns: columns,
                gap: 12,
                alignItems: "center",
                padding: "10px 0",
                borderBottom: "1px solid var(--line)",
                fontSize: 13,
              }}
            >
              <span style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>
                {row.model}
              </span>
              <span style={{ color: "var(--muted)", minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>
                {row.purpose}
              </span>
              <span style={{ color: noisy ? "var(--accent)" : "var(--muted)", fontWeight: noisy ? 600 : 400 }}>
                {row.prompt_version}
              </span>
              <span style={{ textAlign: "right" }}>{row.calls}</span>
              <span style={{ textAlign: "right", color: row.errors > 0 ? "var(--accent)" : "var(--muted)" }}>
                {row.errors}
              </span>
              <span style={{ textAlign: "right", color: "var(--muted)" }}>{seconds(row.p50_ms)}</span>
              <span style={{ textAlign: "right", color: "var(--muted)" }}>{seconds(row.p95_ms)}</span>
              <span
                style={{
                  textAlign: "right",
                  color: row.avg_attempts >= RETRY_ALARM ? "var(--accent)" : "var(--muted)",
                  fontWeight: row.avg_attempts >= RETRY_ALARM ? 600 : 400,
                }}
              >
                {row.avg_attempts.toFixed(2)}
              </span>
              <span style={{ textAlign: "right" }}>{money(row.cost_usd)}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function Metric({ label, value, alarm }: { label: string; value: string; alarm?: boolean }) {
  return (
    <div>
      <div
        style={{
          fontSize: 26,
          letterSpacing: "-.02em",
          color: alarm ? "var(--accent)" : "var(--ink)",
        }}
      >
        {value}
      </div>
      <div style={{ fontSize: 12, color: "var(--muted)" }}>{label}</div>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div style={{ marginBottom: 34 }}>
      <Kicker style={{ paddingBottom: 12, borderBottom: "2px solid var(--line-strong)" }}>
        {title}
      </Kicker>
      {children}
    </div>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div style={{ padding: "20px 0", fontSize: 13, color: "var(--muted)" }}>{children}</div>;
}

function ago(iso: string): string {
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function IssueList({ rows }: { rows: IssueGroup[] }) {
  const [open, setOpen] = useState<string | null>(null);
  if (rows.length === 0) return <Empty>No issues in this period</Empty>;
  return (
    <>
      {rows.map((row) => {
        const key = `${row.kind}-${row.source}-${row.interview_id ?? ""}`;
        const expanded = open === key;
        return (
          <div
            key={key}
            onClick={() => setOpen(expanded ? null : key)}
            title={row.message}
            style={{ padding: "12px 0", borderBottom: "1px solid var(--line)", cursor: "pointer" }}
          >
            <div style={{ display: "flex", gap: 10, alignItems: "baseline" }}>
              <span
                role="img"
                aria-label={row.severity}
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: "50%",
                  flex: "none",
                  alignSelf: "center",
                  background: row.severity === "error" ? "#d64545" : "#e0a030",
                }}
              />
              <span style={{ fontSize: 14, fontWeight: 600 }}>{row.title}</span>
              <span
                style={{
                  fontSize: 10,
                  letterSpacing: ".12em",
                  textTransform: "uppercase",
                  color: "var(--muted)",
                }}
              >
                {row.source}
              </span>
              <span style={{ fontSize: 12, color: "var(--muted)" }}>×{row.count}</span>
              <span
                title={new Date(row.last_seen).toLocaleString()}
                style={{ fontSize: 12, color: "var(--muted)", marginLeft: "auto" }}
              >
                {ago(row.last_seen)}
              </span>
            </div>
            <div
              style={{
                marginTop: 4,
                fontSize: 12,
                color: "var(--muted)",
                wordBreak: "break-word",
                ...(expanded
                  ? { whiteSpace: "pre-wrap" }
                  : { whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }),
              }}
            >
              {row.message}
            </div>
          </div>
        );
      })}
    </>
  );
}


/**
 * One tile per key or service the product depends on. A revoked or expired key
 * shows here before an interview has a chance to fail on it.
 */
function ProviderStrip({ rows }: { rows: ProviderStatus[] | null }) {
  if (rows === null) return <Empty>Checking keys…</Empty>;
  const label = { ok: "Working", failing: "Failing", not_configured: "Not set" } as const;
  // Same shape as the metrics row above: a value over a muted label, with the
  // accent colour reserved for what needs attention.
  return (
    <div style={{ display: "flex", gap: 34, flexWrap: "wrap" }}>
      {rows.map((row) => (
        <div key={row.name} title={row.detail} style={{ minWidth: 0, maxWidth: 320 }}>
          <div
            style={{
              fontSize: 26,
              letterSpacing: "-.02em",
              color: row.state === "ok" ? "var(--ink)" : "var(--accent)",
            }}
          >
            {label[row.state]}
          </div>
          <div style={{ fontSize: 12, color: "var(--muted)" }}>{row.name}</div>
          {row.state !== "ok" && (
            <div
              style={{
                fontSize: 12,
                color: "var(--muted)",
                marginTop: 4,
                overflowWrap: "anywhere",
              }}
            >
              {row.detail}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
