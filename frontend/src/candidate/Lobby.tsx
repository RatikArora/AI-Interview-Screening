import { useRef } from "react";

import type { InterviewStatus } from "../api";
import { Kicker, NumberedRows } from "../ui";

export function Lobby({
  status,
  onStart,
}: {
  status: InterviewStatus;
  onStart: () => void;
}) {
  const panel = useRef<HTMLDivElement>(null);

  const facts = [
    {
      n: "01",
      title: `About ${status.scheduled_minutes} minutes, a few short sections`,
      body: "Your résumé, one piece of your own code, how you work with others, then your questions for us.",
    },
    {
      n: "02",
      title: "An automated interviewer asks the questions",
      body: "A person chose and reviewed every topic before this call. It phrases the questions itself and will answer yours, but it cannot go outside those topics and it decides nothing.",
    },
    {
      n: "03",
      title: "Nothing here scores you",
      body: "You will not see a result, a rating or a progress grade. A human on the hiring team reads the conversation afterwards.",
    },
    {
      n: "04",
      title: "If your connection drops",
      body: "Rejoin and the interview resumes at the question you were on. Nothing you said is lost.",
    },
  ];

  return (
    <div
      className="pane-split"
      style={{ flex: 1, display: "grid", gridTemplateColumns: "1fr 1fr", minHeight: 0 }}
    >
      <div
        style={{
          borderRight: "2px solid var(--line-strong)",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          padding: "40px 48px",
        }}
      >
        <Kicker>AI Interview Screening</Kicker>
        <div style={{ maxWidth: 520 }}>
          <Kicker style={{ marginBottom: 20 }}>Waiting room</Kicker>
          <h1 style={{ fontSize: 44, lineHeight: 1.06, letterSpacing: "-.02em", margin: "0 0 20px" }}>
            {status.role_title}
            <br />
            first-round screening
          </h1>
          <p
            style={{
              fontSize: 17,
              lineHeight: 1.6,
              color: "var(--muted)",
              margin: "0 0 28px",
              maxWidth: "44ch",
              textWrap: "pretty",
            }}
          >
            A {status.scheduled_minutes}-minute voice conversation about work you have already done.
            Your interviewer has read your résumé. There is no test to pass here and no answer to
            prepare.
          </p>
          <div style={{ display: "flex", gap: 12 }}>
            <button
              onClick={onStart}
              className="btn btn-primary"
              style={{ fontSize: 14, padding: "14px 22px" }}
            >
              {status.in_progress ? "Rejoin the interview" : "Check my devices"}
            </button>
            <button
              onClick={() => panel.current?.scrollIntoView({ behavior: "smooth" })}
              className="btn btn-secondary"
              style={{ fontSize: 14, padding: "14px 22px" }}
            >
              What to expect
            </button>
          </div>
        </div>
        <div style={{ fontSize: 12, color: "var(--muted)" }}>{status.candidate_name}</div>
      </div>

      <div
        ref={panel}
        style={{
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          padding: "40px 48px",
          overflow: "auto",
        }}
      >
        <Kicker
          style={{ paddingBottom: 14, borderBottom: "2px solid var(--line-strong)" }}
        >
          How this runs
        </Kicker>
        <NumberedRows rows={facts} />
      </div>
    </div>
  );
}
