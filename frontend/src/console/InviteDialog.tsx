import { useState } from "react";

import type { InviteMinted } from "../api";
import { Rule } from "../ui";

/**
 * The whole invitation, ready to paste.
 *
 * This system sends no email. The recruiter sends it from their own account,
 * which is why the message is composed here rather than improvised — and why
 * the link is shown exactly once: it is stored hashed and cannot be recovered,
 * only replaced.
 */
export function InviteDialog({ invite, onClose }: { invite: InviteMinted; onClose: () => void }) {
  const [copied, setCopied] = useState<string | null>(null);

  const copy = async (label: string, text: string) => {
    await navigator.clipboard.writeText(text);
    setCopied(label);
    window.setTimeout(() => setCopied(null), 2000);
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        background: "color-mix(in srgb,#141312 55%,transparent)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 24,
        zIndex: 10,
      }}
    >
      <div
        onClick={(event) => event.stopPropagation()}
        style={{
          background: "var(--bg)",
          border: "2px solid var(--line-strong)",
          maxWidth: 640,
          width: "100%",
          maxHeight: "86vh",
          overflow: "auto",
          padding: "30px 32px",
        }}
      >
        <h3 style={{ fontSize: 24, letterSpacing: "-.01em", margin: "0 0 12px" }}>
          Send this to the candidate
        </h3>
        <p style={{ fontSize: 14, lineHeight: 1.6, color: "var(--muted)", margin: "0 0 20px" }}>
          Shown once — the link is stored hashed and cannot be recovered afterwards, only replaced.
          It expires on {new Date(invite.expires_at).toLocaleString()}.
        </p>

        <Row label="Link" value={invite.invite_url} onCopy={copy} mono />
        <Row label="Subject" value={invite.email_subject} onCopy={copy} />
        <Row label="Body" value={invite.email_body} onCopy={copy} multiline />

        <Rule style={{ margin: "20px 0" }} />
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <button onClick={onClose} className="btn btn-primary" style={{ fontSize: 14, padding: "13px 20px" }}>
            Done
          </button>
          {copied && <span style={{ fontSize: 13, color: "var(--muted)" }}>{copied} copied</span>}
        </div>
      </div>
    </div>
  );
}

function Row({
  label,
  value,
  onCopy,
  mono = false,
  multiline = false,
}: {
  label: string;
  value: string;
  onCopy: (label: string, text: string) => Promise<void>;
  mono?: boolean;
  multiline?: boolean;
}) {
  return (
    <div style={{ marginBottom: 16 }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          marginBottom: 6,
        }}
      >
        <span
          style={{
            fontSize: 10,
            letterSpacing: ".14em",
            textTransform: "uppercase",
            color: "var(--muted)",
          }}
        >
          {label}
        </span>
        <button onClick={() => void onCopy(label, value)} className="btn btn-ghost" style={{ fontSize: 12 }}>
          Copy
        </button>
      </div>
      <div
        style={{
          border: "1px solid var(--line)",
          background: "var(--surface)",
          padding: "10px 12px",
          fontSize: 13,
          lineHeight: 1.6,
          fontFamily: mono ? "ui-monospace,Menlo,monospace" : undefined,
          whiteSpace: multiline ? "pre-wrap" : "nowrap",
          overflow: "auto",
          maxHeight: multiline ? 260 : undefined,
        }}
      >
        {value}
      </div>
    </div>
  );
}
