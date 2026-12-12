import { useEffect, useState } from "react";

import type { SectionState } from "../live";
import { Kicker, Notice, NumberedRows, Rule } from "../ui";

export function Declined({ onBack }: { onBack: () => void }) {
  return (
    <Notice kicker="Session closed" title="You declined recording, so we did not start.">
      <p
        style={{
          fontSize: 16,
          lineHeight: 1.65,
          color: "var(--muted)",
          maxWidth: "52ch",
          margin: "0 0 10px",
          textWrap: "pretty",
        }}
      >
        Nothing was captured. Your recruiter has been told you would prefer a different format and
        will contact you about a live conversation with a person instead.
      </p>
      <Rule style={{ margin: "26px 0" }} />
      <button
        onClick={onBack}
        className="btn btn-secondary"
        style={{ fontSize: 14, padding: "13px 20px" }}
      >
        Go back to the consent screen
      </button>
    </Notice>
  );
}

/**
 * Shown while LiveKit is re-establishing the connection.
 *
 * Everything on the right is read from what this browser already received —
 * the backend is unreachable by definition at this moment, so a screen that
 * needed to ask it anything would be blank exactly when it matters.
 */
export function Reconnecting({
  section,
  answered,
  onLeave,
}: {
  section: SectionState | null;
  answered: number;
  onLeave: () => void;
}) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => window.clearInterval(id);
  }, []);

  const held = [
    {
      k: "Section",
      v: section
        ? `${section.section} of ${section.total_sections} — ${section.section_title}`
        : "—",
    },
    { k: "Answers already captured", v: String(answered) },
    { k: "Disconnected", v: `${seconds} second${seconds === 1 ? "" : "s"} ago` },
  ];

  return (
    <div
      className="pane-split"
      style={{
        flex: 1,
        display: "grid",
        gridTemplateColumns: "minmax(0,1fr) 460px",
        minHeight: 0,
      }}
    >
      <div
        style={{
          borderRight: "2px solid var(--line-strong)",
          display: "flex",
          alignItems: "center",
          padding: "0 6vw",
        }}
      >
        <div style={{ maxWidth: 560 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 22 }}>
            <span
              style={{
                width: 8,
                height: 8,
                background: "var(--ink)",
                opacity: 0.5,
                borderRadius: "50%",
                animation: "recdot 1.8s ease-in-out infinite",
              }}
            />
            <Kicker>Restoring your interview</Kicker>
          </div>
          <h1 style={{ fontSize: 40, lineHeight: 1.1, letterSpacing: "-.02em", margin: "0 0 18px" }}>
            We&rsquo;ll pick up exactly where you left off.
          </h1>
          <p
            style={{
              fontSize: 16,
              lineHeight: 1.65,
              color: "var(--muted)",
              maxWidth: "50ch",
              margin: "0 0 8px",
              textWrap: "pretty",
            }}
          >
            Your connection dropped. Nothing you have already said is lost, and the interview is
            held at the question you were answering. When it returns, the interviewer will ask that
            question again before you continue.
          </p>
          <p
            style={{
              fontSize: 16,
              lineHeight: 1.65,
              color: "var(--muted)",
              maxWidth: "50ch",
              margin: 0,
              textWrap: "pretty",
            }}
          >
            You do not need to do anything. Stay on this page.
          </p>
          <Rule style={{ margin: "30px 0 18px" }} />
          <button
            onClick={onLeave}
            className="btn btn-ghost"
            style={{ fontSize: 14, padding: "13px 8px" }}
          >
            Leave instead
          </button>
        </div>
      </div>
      <div style={{ padding: "44px 40px", display: "flex", flexDirection: "column" }}>
        <Kicker style={{ paddingBottom: 12, borderBottom: "2px solid var(--line-strong)" }}>
          Held state
        </Kicker>
        {held.map((row) => (
          <div
            key={row.k}
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 20,
              padding: "15px 0",
              borderBottom: "1px solid var(--line)",
              fontSize: 14,
            }}
          >
            <span style={{ color: "var(--muted)", flex: "none" }}>{row.k}</span>
            <span style={{ textAlign: "right" }}>{row.v}</span>
          </div>
        ))}
        <div
          style={{
            fontSize: 12,
            color: "var(--muted)",
            marginTop: 20,
            lineHeight: 1.55,
            textWrap: "pretty",
          }}
        >
          Recording is paused while you are disconnected. The gap is noted in the transcript.
        </div>
      </div>
    </div>
  );
}

export function Ended({ onRequestCopy }: { onRequestCopy: () => Promise<string> }) {
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const steps = [
    {
      n: "01",
      title: "A recruiter reviews the conversation",
      body: "They read the transcript alongside the recording. Usually within two working days.",
    },
    {
      n: "02",
      title: "You hear back either way",
      body: "By email, within five working days, whatever the outcome.",
    },
    {
      n: "03",
      title: "If it moves forward",
      body: "The next round is a technical conversation with engineers on the team.",
    },
  ];

  return (
    <div
      className="pane-split"
      style={{
        flex: 1,
        display: "grid",
        gridTemplateColumns: "minmax(0,1fr) 460px",
        minHeight: 0,
      }}
    >
      <div
        style={{
          borderRight: "2px solid var(--line-strong)",
          display: "flex",
          alignItems: "center",
          padding: "0 6vw",
        }}
      >
        <div style={{ maxWidth: 560 }}>
          <Kicker style={{ marginBottom: 20 }}>Interview ended</Kicker>
          <h1 style={{ fontSize: 42, lineHeight: 1.08, letterSpacing: "-.02em", margin: "0 0 18px" }}>
            That&rsquo;s everything. Thank you for your time.
          </h1>
          <p
            style={{
              fontSize: 16,
              lineHeight: 1.65,
              color: "var(--muted)",
              maxWidth: "50ch",
              margin: "0 0 8px",
              textWrap: "pretty",
            }}
          >
            The recording has stopped and the conversation has been sent to the hiring team at
            Acme. A person reads it and decides what happens next.
          </p>
          <p
            style={{
              fontSize: 16,
              lineHeight: 1.65,
              color: "var(--muted)",
              maxWidth: "50ch",
              margin: 0,
              textWrap: "pretty",
            }}
          >
            You will hear from your recruiter within five working days, either way. You can close
            this tab now.
          </p>
          <Rule style={{ margin: "30px 0 18px" }} />
          {message ? (
            <div style={{ fontSize: 14, color: "var(--muted)", maxWidth: "50ch", textWrap: "pretty" }}>
              {message}
            </div>
          ) : (
            <button
              onClick={() => {
                setBusy(true);
                void onRequestCopy()
                  .then(setMessage)
                  .finally(() => setBusy(false));
              }}
              disabled={busy}
              className="btn btn-secondary"
              style={{ fontSize: 14, padding: "13px 20px" }}
            >
              Request a copy of my recording
            </button>
          )}
        </div>
      </div>
      <div style={{ padding: "44px 40px", display: "flex", flexDirection: "column" }}>
        <Kicker style={{ paddingBottom: 12, borderBottom: "2px solid var(--line-strong)" }}>
          What happens next
        </Kicker>
        <NumberedRows rows={steps} />
      </div>
    </div>
  );
}
