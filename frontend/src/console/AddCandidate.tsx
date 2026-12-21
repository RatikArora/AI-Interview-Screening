import { useEffect, useId, useRef, useState } from "react";

import {
  ApiError,
  recruiter,
  type ExtractedDocument,
  type NewInterview,
  type RoleSummary,
} from "../api";
import { ErrorText, Kicker, Picker } from "../ui";

// Mirrors MIN_DOCUMENT_CHARS in the recruiter router. Enforced there too — this
// only means the form says so before a submit fails.
const MIN_DOCUMENT_CHARS = 200;

/**
 * Résumé in, interview out.
 *
 * Two steps rather than one, because the recruiter should see what we actually
 * read out of the PDF before a preparation run is spent on it — a résumé that
 * extracts badly produces an interview built on nothing, and that stays
 * invisible until a candidate is on the call.
 *
 * One file at a time on purpose. The design shows a queue of fifty; there is
 * usually one résumé, and a bulk path would mostly be a way to start fifty
 * preparation runs by accident.
 */
export function AddCandidate({ onCreated }: { onCreated: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [document, setDocument] = useState<ExtractedDocument | null>(null);
  const [state, setState] = useState<"idle" | "parsing" | "creating">("idle");
  const [error, setError] = useState<string | null>(null);

  const take = async (file: File | undefined) => {
    if (!file) return;
    setError(null);
    setState("parsing");
    try {
      setDocument(await recruiter.extract(file));
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.detail : "That file could not be read.");
    } finally {
      setState("idle");
    }
  };

  const create = async (form: NewInterview) => {
    setState("creating");
    setError(null);
    try {
      await recruiter.create(form);
      setDocument(null);
      onCreated();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.detail : "Could not create the interview.");
    } finally {
      setState("idle");
    }
  };

  return (
    <>
      <Kicker style={{ paddingBottom: 12, borderBottom: "2px solid var(--line-strong)" }}>
        Add a candidate
      </Kicker>

      <div
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          void take(event.dataTransfer.files[0]);
        }}
        role="button"
        tabIndex={0}
        onClick={() => input.current?.click()}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            input.current?.click();
          }
        }}
        style={{
          border: `1px dashed ${dragging ? "var(--accent)" : "var(--line-strong)"}`,
          padding: "30px 20px",
          margin: "18px 0 10px",
          cursor: "pointer",
        }}
      >
        <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 6 }}>
          {state === "parsing" ? "Reading the résumé…" : "Drop a résumé here"}
        </div>
        <div style={{ fontSize: 13, color: "var(--muted)", lineHeight: 1.55, textWrap: "pretty" }}>
          PDF, DOCX, TXT or MD. You see the text we read before any preparation is spent on it, and
          you review the questions before a link goes out.
        </div>
        <input
          ref={input}
          type="file"
          accept=".pdf,.docx,.txt,.md"
          hidden
          onChange={(event) => void take(event.target.files?.[0])}
        />
      </div>

      {error && <ErrorText style={{ padding: "6px 0" }}>{error}</ErrorText>}

      {document && (
        <NewInterviewForm
          document={document}
          busy={state === "creating"}
          onCancel={() => setDocument(null)}
          onSubmit={(form) => void create(form)}
        />
      )}
    </>
  );
}

function NewInterviewForm({
  document,
  busy,
  onCancel,
  onSubmit,
}: {
  document: ExtractedDocument;
  busy: boolean;
  onCancel: () => void;
  onSubmit: (form: NewInterview) => void;
}) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [roleTitle, setRoleTitle] = useState("");
  const [jobDescription, setJobDescription] = useState("");
  // Empty means "paste one instead". The registry is the normal path — the
  // description for an opening is written once, not once per candidate.
  const [roleId, setRoleId] = useState("");
  const [roles, setRoles] = useState<RoleSummary[]>([]);

  useEffect(() => {
    void recruiter
      .roles()
      .then((list) => {
        setRoles(list);
        if (list.length) setRoleId(list[0]!.id);
      })
      .catch(() => setRoles([]));
  }, []);
  const [github, setGithub] = useState("");
  // Matches default_interview_minutes on the backend, which moved to 15. The
  // form was still offering 25 and quietly overriding it on every interview.
  const [minutes, setMinutes] = useState(15);
  const [notes, setNotes] = useState("");
  const [difficulty, setDifficulty] = useState<"easy" | "standard" | "hard" | "expert">("easy");
  // Comma/enter-separated tags the recruiter wants the interview to weight.
  const [focus, setFocus] = useState<string[]>([]);
  const [focusDraft, setFocusDraft] = useState("");
  const [showText, setShowText] = useState(false);
  const roleLabelId = useId();
  const difficultyLabelId = useId();
  const focusLabelId = useId();
  const lengthLabelId = useId();

  const addFocus = () => {
    const tag = focusDraft.trim();
    if (tag && !focus.includes(tag) && focus.length < 8) setFocus([...focus, tag]);
    setFocusDraft("");
  };

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit({
          candidate_name: name.trim(),
          candidate_email: email.trim(),
          resume_text: document.text,
          ...(roleId
            ? { role_id: roleId }
            : { role_title: roleTitle.trim(), job_description: jobDescription.trim() }),
          github_url: github.trim() || undefined,
          scheduled_minutes: minutes,
          recruiter_notes: notes.trim() || undefined,
          difficulty,
          focus_areas: focus.length ? focus : undefined,
        });
      }}
      style={{ display: "flex", flexDirection: "column", gap: 10, paddingTop: 6 }}
    >
      <div style={{ fontSize: 12, color: "var(--muted)" }}>
        {document.filename} &middot; {document.characters.toLocaleString()} characters read{" "}
        <button
          type="button"
          onClick={() => setShowText((open) => !open)}
          className="btn btn-ghost"
          style={{ fontSize: 12 }}
        >
          {showText ? "Hide" : "Check it"}
        </button>
      </div>

      {showText && (
        <pre
          style={{
            margin: 0,
            maxHeight: 220,
            overflow: "auto",
            background: "var(--surface)",
            border: "1px solid var(--line)",
            padding: 12,
            fontSize: 12,
            lineHeight: 1.5,
            whiteSpace: "pre-wrap",
          }}
        >
          {document.text}
        </pre>
      )}

      <Field label="Candidate name" value={name} onChange={setName} required />
      <Field label="Candidate email" value={email} onChange={setEmail} type="email" required />
      <div role="group" aria-labelledby={roleLabelId}>
        <span id={roleLabelId} className="label">
          Role
        </span>
        <div style={{ marginTop: 6 }}>
          <Picker
            value={roleId}
            onChange={setRoleId}
            options={[
              ...roles.map((role) => ({
                value: role.id,
                label: `${role.title}${role.department ? ` — ${role.department}` : ""}${role.prepared ? " ✓" : ""}`,
              })),
              { value: "", label: "Paste a different one…" },
            ]}
            placeholder="Search roles"
            label="Role"
          />
        </div>
      </div>

      {/* Only when nothing in the registry fits. The whole point of the
          registry is that this pair is filled in once per opening, not once
          per candidate. */}
      {!roleId && (
        <>
          <Field label="Role title" value={roleTitle} onChange={setRoleTitle} required />
          <Field
            label="Job description"
            value={jobDescription}
            onChange={setJobDescription}
            textarea
            required
            minLength={MIN_DOCUMENT_CHARS}
            hint={
              jobDescription.trim().length >= MIN_DOCUMENT_CHARS
                ? `${jobDescription.trim().length} characters`
                : `${jobDescription.trim().length} of ${MIN_DOCUMENT_CHARS} characters — paste the real posting, not a title`
            }
          />
        </>
      )}
      <Field label="GitHub URL (optional)" value={github} onChange={setGithub} />
      <Field
        label="How to run this interview (optional)"
        value={notes}
        onChange={setNotes}
        textarea
        hint="Free-text on top of the controls below. Say what to go hard on, which claims to make them prove — e.g. “verify the Kafka and system-design claims, don't accept hand-wavy answers.”"
      />

      <div role="group" aria-labelledby={difficultyLabelId}>
        <span id={difficultyLabelId} className="label">
          Difficulty
        </span>
        <div className="chips" style={{ marginTop: 6 }}>
          {DIFFICULTIES.map((option) => (
            <button
              key={option.value}
              type="button"
              className="chip"
              aria-pressed={difficulty === option.value}
              onClick={() => setDifficulty(option.value)}
            >
              {option.label}
            </button>
          ))}
        </div>
        <div style={{ ...hintStyle, marginTop: 6 }}>
          {DIFFICULTIES.find((option) => option.value === difficulty)?.hint}
        </div>
      </div>

      <div role="group" aria-labelledby={focusLabelId}>
        <span id={focusLabelId} className="label">
          Focus areas (optional)
        </span>
        <div style={{ display: "flex", gap: 6, marginTop: 6, flexWrap: "wrap" }}>
          {focus.map((tag) => (
            <button
              key={tag}
              type="button"
              onClick={() => setFocus(focus.filter((t) => t !== tag))}
              className="chip"
              aria-label={`Remove ${tag}`}
              title="Remove"
            >
              {tag} ✕
            </button>
          ))}
        </div>
        <input
          className="input"
          value={focusDraft}
          onChange={(event) => setFocusDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === ",") {
              event.preventDefault();
              addFocus();
            }
          }}
          onBlur={addFocus}
          placeholder="Type an area and press Enter — e.g. system design, incident response"
          style={{ marginTop: 6 }}
          aria-labelledby={focusLabelId}
          disabled={focus.length >= 8}
        />
      </div>

      <div role="group" aria-labelledby={lengthLabelId}>
        <span id={lengthLabelId} className="label">
          Length
        </span>
        <div className="chips" style={{ marginTop: 6 }}>
          {[15, 20, 25, 30, 40].map((option) => (
            <button
              key={option}
              type="button"
              className="chip"
              aria-pressed={minutes === option}
              onClick={() => setMinutes(option)}
            >
              {option} min
            </button>
          ))}
        </div>
      </div>

      <div style={{ display: "flex", gap: 8, paddingTop: 4 }}>
        <button type="submit" disabled={busy} className="btn btn-primary" style={{ fontSize: 13 }}>
          {busy ? "Building…" : "Build the interview"}
        </button>
        <button type="button" onClick={onCancel} className="btn btn-secondary" style={{ fontSize: 13 }}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function Field({
  label,
  value,
  onChange,
  type = "text",
  textarea = false,
  required = false,
  minLength,
  hint,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  textarea?: boolean;
  required?: boolean;
  minLength?: number;
  hint?: string;
}) {
  const short = minLength !== undefined && value.trim().length < minLength;
  return (
    <label className="label" style={{ display: "block" }}>
      {label}
      {textarea ? (
        <textarea
          className="input"
          required={required}
          minLength={minLength}
          value={value}
          rows={4}
          onChange={(event) => onChange(event.target.value)}
          style={{ marginTop: 6, resize: "vertical" }}
        />
      ) : (
        <input
          className="input"
          type={type}
          required={required}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          style={{ marginTop: 6 }}
        />
      )}
      {hint && (
        <div
          style={{
            marginTop: 4,
            fontSize: 11,
            textTransform: "none",
            letterSpacing: 0,
            color: short ? "var(--accent)" : "var(--muted)",
          }}
        >
          {hint}
        </div>
      )}
    </label>
  );
}

const DIFFICULTIES = [
  { value: "easy", label: "Easy", hint: "Simple questions, read-the-code only." },
  { value: "standard", label: "Standard", hint: "A normal screen." },
  { value: "hard", label: "Hard", hint: "Pushes for specifics, no hand-waving." },
  { value: "expert", label: "Expert", hint: "Senior bar, verifies every claim." },
] as const;

const hintStyle: React.CSSProperties = {
  fontSize: 12,
  color: "var(--muted)",
  textTransform: "none",
  letterSpacing: 0,
};
