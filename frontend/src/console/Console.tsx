import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  auth,
  recruiter,
  type CopyRequest,
  type InterviewListItem,
  type InviteMinted,
  type Recruiter,
  type RoleSummary,
} from "../api";
import { asButton, ConfirmDialog, ErrorText, Kicker, Picker } from "../ui";
import { AddCandidate } from "./AddCandidate";
import { InviteDialog } from "./InviteDialog";
import { CandidateDrawer } from "./CandidateDrawer";
import { Ops } from "./Ops";
import { Roles } from "./Roles";

// "Question sets" was drawn in the design, never built, and shown greyed with a
// "Not built yet" tooltip — a promise the product broke every time someone
// clicked it. Still gone. "Operations" replaces the reserved Analytics slot and
// is real: it reads the llm_calls ledger and the interview error columns.
const NAV = ["Candidates", "Roles", "Operations"] as const;
type Tab = (typeof NAV)[number];

export function Console({ me, onSignedOut }: { me: Recruiter; onSignedOut: () => void }) {
  const [rows, setRows] = useState<InterviewListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [copyRequests, setCopyRequests] = useState<CopyRequest[]>([]);
  const [invite, setInvite] = useState<InviteMinted | null>(null);
  const [openFor, setOpenFor] = useState<InterviewListItem | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("Candidates");
  const [roles, setRoles] = useState<RoleSummary[]>([]);
  const [roleId, setRoleId] = useState("");
  const [stage, setStage] = useState("");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<"recent" | "coverage">("recent");

  const refresh = useCallback(async () => {
    try {
      const [page, requests] = await Promise.all([
        recruiter.list({
          limit: 50,
          role_id: roleId || undefined,
          status: stage || undefined,
          search: search.trim() || undefined,
          sort,
        }),
        recruiter.copyRequests(),
      ]);
      setRows(page.items);
      setTotal(page.total);
      setCopyRequests(requests);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.detail : "Could not load the candidate list.");
    }
  }, [roleId, stage, search, sort]);

  // The role picker is loaded once; roles change when somebody imports them,
  // not while a list is being filtered.
  useEffect(() => {
    void recruiter
      .roles()
      .then(setRoles)
      .catch(() => setRoles([]));
  }, []);

  useEffect(() => {
    void refresh();
    // Preparation runs in a worker and finishes without telling anyone, so the
    // list is re-read on a slow timer. Not a websocket: this screen sits open
    // all day and a stage that lands ten seconds late costs nobody anything.
    const id = window.setInterval(() => void refresh(), 15_000);
    return () => window.clearInterval(id);
  }, [refresh]);

  // Minting a link revokes the previous one (only its hash is stored, so it
  // cannot be shown again). Re-show a link minted in this tab instead of
  // silently killing the one the candidate may already have, and ask before
  // replacing one minted elsewhere.
  const minted = useRef(new Map<string, InviteMinted>());
  const [replacing, setReplacing] = useState<InterviewListItem | null>(null);
  const sendLink = async (row: InterviewListItem, confirmed = false) => {
    const known = minted.current.get(row.interview_id);
    if (known) {
      setInvite(known);
      return;
    }
    if (row.invite_sent && !confirmed) {
      setReplacing(row);
      return;
    }
    try {
      const fresh = await recruiter.invite(row.interview_id);
      minted.current.set(row.interview_id, fresh);
      setInvite(fresh);
      void refresh();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.detail : "Could not mint an invite link.");
    }
  };

  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
      <header
        className="app-header"
        style={{
          height: 52,
          flex: "none",
          borderBottom: "2px solid var(--line-strong)",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "0 24px",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 22 }}>
          <span
            style={{
              fontSize: 11,
              letterSpacing: ".16em",
              textTransform: "uppercase",
              whiteSpace: "nowrap",
            }}
          >
            AI Interview Screening
          </span>
          <span style={{ width: 1, height: 14, background: "var(--line)", flex: "none" }} />
          <div className="tabs" role="tablist" style={{ border: "none" }}>
            {NAV.map((item) => (
              <button
                key={item}
                role="tab"
                aria-selected={tab === item}
                onClick={() => setTab(item)}
                className="tab"
                style={{ whiteSpace: "nowrap" }}
              >
                {item}
              </button>
            ))}
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          <span style={{ fontSize: 12, color: "var(--muted)" }}>{me.email}</span>
          <button
            onClick={() => void auth.logout().then(onSignedOut)}
            className="btn btn-ghost"
            style={{ fontSize: 12 }}
          >
            Sign out
          </button>
        </div>
      </header>

      {tab === "Roles" && <Roles />}
      {tab === "Operations" && <Ops />}

      <div
        className="console-grid"
        style={{ flex: 1, minHeight: 0, display: tab === "Candidates" ? "grid" : "none" }}
      >
        <div
          style={{
            minHeight: 0,
            overflow: "auto",
            padding: "30px 32px",
            borderRight: "2px solid var(--line-strong)",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "flex-end",
              marginBottom: 22,
            }}
          >
            <div>
              <Kicker style={{ marginBottom: 6 }}>
                {roles.find((role) => role.id === roleId)?.title ?? "All roles"}
              </Kicker>
              <h2 style={{ fontSize: 28, letterSpacing: "-.02em", margin: 0 }}>
                {total} candidate{total === 1 ? "" : "s"}
              </h2>
            </div>
          </div>

          <div className="toolbar" style={{ marginBottom: 12 }}>
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search name or email"
              className="input search"
              aria-label="Search candidates"
            />
            <Picker
              value={roleId}
              onChange={setRoleId}
              options={roles.map((role) => ({ value: role.id, label: role.title }))}
              allLabel="Every role"
              placeholder="Search roles"
              label="Filter by role"
            />
            <div className="chips" role="group" aria-label="Sort" style={{ marginLeft: "auto" }}>
              {(["recent", "coverage"] as const).map((option) => (
                <button
                  key={option}
                  onClick={() => setSort(option)}
                  className="chip"
                  aria-pressed={sort === option}
                  title={
                    option === "coverage"
                      ? "Most complete interviews first — how much was assessed, not how good the candidate is"
                      : "Newest first"
                  }
                >
                  {option === "recent" ? "Newest" : "Most covered"}
                </button>
              ))}
            </div>
          </div>

          <div className="chips" style={{ marginBottom: 20, alignItems: "center" }}>
            <button className="chip" aria-pressed={stage === ""} onClick={() => setStage("")}>
              All stages
            </button>
            {STAGE_FILTERS.map((option) => (
              <button
                key={option.value}
                className="chip"
                aria-pressed={stage === option.value}
                onClick={() => setStage(stage === option.value ? "" : option.value)}
              >
                {option.label}
              </button>
            ))}
            {(roleId || stage || search) && (
              <button
                onClick={() => {
                  setRoleId("");
                  setStage("");
                  setSearch("");
                }}
                className="btn btn-ghost"
                style={{ fontSize: 12, color: "var(--accent)", marginLeft: 4 }}
              >
                Clear filters
              </button>
            )}
          </div>

          {error && <ErrorText style={{ marginBottom: 16 }}>{error}</ErrorText>}

          <div
            className="row-grid label"
            style={{
              display: "grid",
              gap: 16,
              padding: "0 0 10px",
              borderBottom: "2px solid var(--line-strong)",
            }}
          >
            <span>Candidate</span>
            <span>Stage</span>
            <span>Covered</span>
            <span className="col-created">Created</span>
            <span />
          </div>

          {rows.length === 0 && (
            <div style={{ padding: "28px 0", fontSize: 14, color: "var(--muted)" }}>
              Nobody yet. Drop a résumé on the right to build the first interview.
            </div>
          )}

          {rows.map((row) => (
            <div
              key={row.interview_id}
              className="row-grid row-hover"
              style={{
                display: "grid",
                gap: 16,
                alignItems: "center",
                padding: "14px 8px",
                margin: "0 -8px",
                borderBottom: "1px solid var(--line)",
                fontSize: 14,
              }}
            >
              {/* The whole name cell opens the candidate, at any stage. The
                  stage-specific action on the right is the one thing to do
                  next; this is "show me everything about this person". */}
              <div
                {...asButton(() => setOpenFor(row))}
                style={{ minWidth: 0, cursor: "pointer" }}
                title="Open this candidate"
              >
                <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
                  <span className="avatar" aria-hidden>
                    {initials(row.candidate_name)}
                  </span>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 600 }}>{row.candidate_name}</div>
                    <div
                      style={{
                        fontSize: 12,
                        color: "var(--muted)",
                        display: "-webkit-box",
                        WebkitLineClamp: 2,
                        WebkitBoxOrient: "vertical",
                        overflow: "hidden",
                      }}
                    >
                      {row.meta}
                    </div>
                  </div>
                </div>
              </div>
              <div style={{ minWidth: 0 }}>
                <span className="pill" data-tone={stageTone(row.stage)}>
                  {row.stage}
                </span>
                {row.error && (
                  <div
                    {...asButton(() => setOpenFor(row))}
                    style={{
                      fontSize: 11,
                      color: "var(--accent)",
                      cursor: "pointer",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                    title={row.error}
                  >
                    {row.error}
                  </div>
                )}
              </div>
              <Coverage row={row} />
              <div className="col-created" style={{ fontSize: 13, color: "var(--muted)" }}>
                {new Date(row.created_at).toLocaleDateString()}
              </div>
              <div style={{ textAlign: "right" }}>
                <RowAction
                  row={row}
                  onSendLink={() => void sendLink(row)}
                  onRead={() => setOpenFor(row)}
                />
              </div>
            </div>
          ))}
        </div>

        <div
          style={{
            minHeight: 0,
            overflow: "auto",
            padding: "30px 28px",
            display: "flex",
            flexDirection: "column",
          }}
        >
          <AddCandidate onCreated={() => void refresh()} />

          <Kicker
            style={{
              paddingBottom: 12,
              borderBottom: "2px solid var(--line-strong)",
              marginTop: 32,
            }}
          >
            {copyRequests.length > 0 ? "Recording requests" : "Analytics"}
          </Kicker>

          {copyRequests.length === 0 ? (
            <div style={{ border: "1px solid var(--line)", padding: "22px 18px", marginTop: 16 }}>
              <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6 }}>Reserved</div>
              <div
                style={{
                  fontSize: 13,
                  color: "var(--muted)",
                  lineHeight: 1.55,
                  textWrap: "pretty",
                }}
              >
                We have not decided what belongs here yet. It stays empty rather than filled with
                numbers nobody asked for. Candidates never see anything from this panel.
              </div>
            </div>
          ) : (
            copyRequests.map((request) => (
              <div
                key={request.interview_id}
                style={{ padding: "14px 0", borderBottom: "1px solid var(--line)" }}
              >
                <div style={{ fontSize: 14, fontWeight: 600 }}>{request.candidate_name}</div>
                <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 8 }}>
                  {request.candidate_email} &middot; asked{" "}
                  {new Date(request.requested_at).toLocaleDateString()}
                </div>
                <button
                  onClick={() =>
                    void recruiter.markCopySent(request.interview_id).then(() => void refresh())
                  }
                  className="btn btn-secondary"
                  style={{ fontSize: 12, padding: "7px 12px" }}
                >
                  I have sent it
                </button>
              </div>
            ))
          )}
        </div>
      </div>

      {invite && <InviteDialog invite={invite} onClose={() => setInvite(null)} />}
      {replacing && (
        <ConfirmDialog
          title="Issue a new link?"
          body="A link was already issued for this interview. A new one stops the previous link from working."
          confirmLabel="Issue new link"
          onCancel={() => setReplacing(null)}
          onConfirm={() => {
            const row = replacing;
            setReplacing(null);
            void sendLink(row, true);
          }}
        />
      )}
      {openFor && (
        <CandidateDrawer
          interviewId={openFor.interview_id}
          candidateName={openFor.candidate_name}
          onClose={() => setOpenFor(null)}
        />
      )}
    </div>
  );
}

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const first = parts[0]?.[0] ?? "";
  const last = parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? "") : "";
  return (first + last).toUpperCase() || "?";
}

function stageTone(label: string): "live" | "done" | "wait" | "bad" | undefined {
  const text = label.toLowerCase();
  if (text.includes("fail") || text.includes("abandon") || text.includes("expired")) return "bad";
  if (text.includes("interviewing")) return "live";
  if (text.includes("report ready")) return "done";
  if (text.includes("ready") || text.includes("analys") || text.includes("pars") || text.includes("prepar"))
    return "wait";
  return undefined;
}

// Stage values are the backend's InterviewStatus, not the display labels the
// list sends back — the filter goes to the database, the label is cosmetic.
const STAGE_FILTERS = [
  { value: "preparing", label: "Preparing" },
  { value: "ready", label: "Blueprint ready" },
  { value: "in_progress", label: "Interviewing" },
  { value: "completed", label: "Analysing" },
  { value: "analysed", label: "Report ready" },
  { value: "abandoned", label: "Abandoned" },
  { value: "expired", label: "Expired" },
  { value: "failed", label: "Failed" },
] as const;

/**
 * Completeness, shown as a fraction rather than a percentage badge.
 *
 * A percentage invites reading it as a grade, which it is not — it says how
 * much of the plan the interview got through. The invite state it replaced is
 * still visible: the row action says "Send link" or "Resend".
 */
function Coverage({ row }: { row: InterviewListItem }) {
  const coverage = row.coverage;
  if (!coverage) {
    return (
      <div style={{ fontSize: 13, color: "var(--muted)" }}>
        {row.invite_sent ? "Link issued" : "—"}
      </div>
    );
  }
  const partial = (coverage.completeness ?? 1) < 0.6;
  return (
    <div
      style={{ fontSize: 13, color: "var(--muted)" }}
      title={
        `${coverage.assessed} of ${coverage.competencies} competencies assessed` +
        `, ${coverage.strong} with strong evidence. How much the interview covered — not a score.`
      }
    >
      <span style={{ color: partial ? "var(--accent)" : "var(--ink)" }}>
        {coverage.assessed}/{coverage.competencies}
      </span>
      {partial && <span style={{ fontSize: 11 }}> incomplete</span>}
    </div>
  );
}

function RowAction({
  row,
  onSendLink,
  onRead,
}: {
  row: InterviewListItem;
  onSendLink: () => void;
  onRead: () => void;
}) {
  // Matched against the backend's own label map (see _STAGE_LABELS) rather
  // than a status enum, because the list endpoint sends the label and not the
  // status. Adding a stage there without one here leaves a dash, not a crash.
  if (row.stage === "Report ready") {
    return (
      <button onClick={onRead} className="btn btn-ghost" style={{ fontSize: 12 }}>
        Read
      </button>
    );
  }
  // "Interviewed" was matched here and returned the same "Open" button as the
  // fallback below. The backend no longer emits that label at all — a completed
  // interview reads "Analysing" or "Analysis failed" — and both of those want
  // "Open" too, which is what the fallback already gives them.
  if (row.stage === "Blueprint ready") {
    return (
      <button onClick={onSendLink} className="btn btn-ghost" style={{ fontSize: 12 }}>
        {row.invite_sent ? "Resend" : "Send link"}
      </button>
    );
  }
  return (
    <button onClick={onRead} className="btn btn-ghost" style={{ fontSize: 12 }}>
      Open
    </button>
  );
}
