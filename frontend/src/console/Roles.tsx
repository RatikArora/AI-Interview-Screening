import { useCallback, useEffect, useState } from "react";

import { ApiError, recruiter, type RoleSummary } from "../api";
import { ErrorText, Kicker, Rule } from "../ui";

const MIN_DOCUMENT_CHARS = 200;

/**
 * The roles registry.
 *
 * Roles used to be created fresh for every interview from a description pasted
 * by hand, so the same opening existed once per candidate and the text was
 * retyped every time. Written or imported once here, picked from a list after.
 */
export function Roles() {
  const [roles, setRoles] = useState<RoleSummary[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [query, setQuery] = useState("");
  const [onlyActive, setOnlyActive] = useState(false);
  const needle = query.trim().toLowerCase();
  const shown = roles.filter(
    (role) =>
      (!onlyActive || role.interviews > 0) &&
      (!needle ||
        [role.title, role.department, role.location]
          .filter(Boolean)
          .some((field) => String(field).toLowerCase().includes(needle))),
  );

  const load = useCallback(() => {
    void recruiter
      .roles()
      .then(setRoles)
      .catch(() => setRoles([]));
  }, []);

  useEffect(load, [load]);

  const importFromBoard = async () => {
    setBusy(true);
    setNotice(null);
    try {
      const { added, updated } = await recruiter.importRoles();
      setNotice(
        added || updated
          ? `${added} new, ${updated} already here and refreshed.`
          : "Nothing open on the job board right now.",
      );
      load();
    } catch (caught) {
      setNotice(caught instanceof ApiError ? caught.detail : "Could not reach the job board.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ flex: 1, minHeight: 0, overflow: "auto", padding: "30px 32px" }}>
      <Kicker>Roles</Kicker>
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          justifyContent: "space-between",
          gap: 20,
          margin: "6px 0 4px",
        }}
      >
        <h2 style={{ fontSize: 28, letterSpacing: "-.02em", margin: 0 }}>
          {roles.length} {roles.length === 1 ? "role" : "roles"}
        </h2>
        <div style={{ display: "flex", gap: 8 }}>
          <button
            onClick={() => void importFromBoard()}
            disabled={busy}
            className="btn btn-secondary"
            style={{ fontSize: 13, padding: "10px 16px" }}
          >
            {busy ? "Checking otavo.ai…" : "Import from otavo.ai"}
          </button>
          <button
            onClick={() => setAdding((open) => !open)}
            className="btn btn-primary"
            style={{ fontSize: 13, padding: "10px 16px" }}
          >
            {adding ? "Cancel" : "Add a role"}
          </button>
        </div>
      </div>
      <p
        style={{
          fontSize: 13,
          color: "var(--muted)",
          maxWidth: "78ch",
          lineHeight: 1.6,
          margin: "0 0 18px",
          textWrap: "pretty",
        }}
      >
        A description written here is parsed into competencies once. Every candidate for that
        opening reuses it, so nobody pastes the same posting twice and the second interview for a
        role costs less than the first.
      </p>

      {notice && (
        <div style={{ fontSize: 13, color: "var(--muted)", marginBottom: 14 }}>{notice}</div>
      )}

      {adding && <AddRoleForm onAdded={() => { setAdding(false); load(); }} />}

      {roles.length > 0 && (
        <div className="toolbar" style={{ marginBottom: 14 }}>
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search title, team or location"
            className="input search"
            aria-label="Search roles"
          />
          <div className="chips">
            <button className="chip" aria-pressed={!onlyActive} onClick={() => setOnlyActive(false)}>
              All {roles.length}
            </button>
            <button className="chip" aria-pressed={onlyActive} onClick={() => setOnlyActive(true)}>
              With interviews {roles.filter((role) => role.interviews > 0).length}
            </button>
          </div>
        </div>
      )}

      <Rule style={{ margin: "6px 0 0" }} />
      {shown.map((role) => (
        <div
          key={role.id}
          className="row-hover"
          style={{
            display: "grid",
            gridTemplateColumns: "minmax(0,1fr) auto",
            gap: 20,
            alignItems: "center",
            padding: "15px 8px",
            margin: "0 -8px",
            borderBottom: "1px solid var(--line)",
          }}
        >
          <div>
            <div style={{ fontSize: 15, fontWeight: 600 }}>{role.title}</div>
            <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 3 }}>
              {[role.department, role.location, role.source === "otavo" ? "from otavo.ai" : null]
                .filter(Boolean)
                .join(" · ")}
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 18, flex: "none" }}>
            <span style={{ fontSize: 12, color: "var(--muted)" }}>
              {role.interviews} {role.interviews === 1 ? "interview" : "interviews"}
            </span>
            <span
              title={
                role.prepared
                  ? "Competencies already parsed — the next candidate for this role reuses them"
                  : "Parsed the first time a candidate is prepared for it"
              }
              className="pill"
              data-tone={role.prepared ? "done" : undefined}
              style={{ color: role.prepared ? "var(--ink)" : "var(--muted)" }}
            >
              {role.prepared ? "Parsed" : "Not parsed yet"}
            </span>
          </div>
        </div>
      ))}

      {roles.length > 0 && shown.length === 0 && (
        <p style={{ fontSize: 14, color: "var(--muted)", paddingTop: 18 }}>No role matches that search.</p>
      )}

      {roles.length === 0 && (
        <p style={{ fontSize: 14, color: "var(--muted)", paddingTop: 18, textWrap: "pretty" }}>
          Nothing here yet. Import what is open on otavo.ai, or add one by hand.
        </p>
      )}
    </div>
  );
}

function AddRoleForm({ onAdded }: { onAdded: () => void }) {
  const [title, setTitle] = useState("");
  const [department, setDepartment] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const short = description.trim().length < MIN_DOCUMENT_CHARS;

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        setBusy(true);
        setError(null);
        void recruiter
          .addRole({
            title: title.trim(),
            job_description: description.trim(),
            department: department.trim() || undefined,
          })
          .then(onAdded)
          .catch((caught: unknown) =>
            setError(caught instanceof ApiError ? caught.detail : "Could not add that role."),
          )
          .finally(() => setBusy(false));
      }}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 10,
        border: "1px solid var(--line-strong)",
        padding: 18,
        marginBottom: 18,
      }}
    >
      <input
        className="input"
        placeholder="Role title"
        value={title}
        onChange={(event) => setTitle(event.target.value)}
        required
      />
      <input
        className="input"
        placeholder="Department (optional)"
        value={department}
        onChange={(event) => setDepartment(event.target.value)}
      />
      <textarea
        className="input"
        placeholder="Paste the job description"
        rows={7}
        value={description}
        onChange={(event) => setDescription(event.target.value)}
        required
      />
      <div style={{ fontSize: 12, color: short ? "var(--accent)" : "var(--muted)" }}>
        {short
          ? `${description.trim().length} of ${MIN_DOCUMENT_CHARS} characters — paste the real posting, not a title`
          : `${description.trim().length} characters`}
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      <button
        type="submit"
        disabled={busy || short}
        className="btn btn-primary"
        style={{ fontSize: 13, padding: "11px 18px", alignSelf: "flex-start" }}
      >
        {busy ? "Adding…" : "Add to the registry"}
      </button>
    </form>
  );
}
