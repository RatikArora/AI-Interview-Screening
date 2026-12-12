import type { Session } from "../live";

/**
 * What the candidate reads during the interview.
 *
 * Everything here is chosen by the interviewer at the moment it speaks, not by
 * the blueprint: it calls `show_on_screen` with the question as it actually
 * phrased it, and `show_code` when it wants a file of theirs up. The old panel
 * rendered preparation's wording instead, which meant the screen and the voice
 * were asking different questions — a candidate said so mid-interview.
 *
 * No section heading. "Section 2 of 4 — Experience deep dive" is our structure,
 * not theirs; it told the candidate nothing they could act on and appeared
 * twice on the same screen. The recruiter still sees sections everywhere.
 */
export function Stage({ session }: { session: Session }) {
  const { section, displayed, spoken, latest, code } = session;
  // A chosen question is a headline. Anything else is the interviewer talking,
  // and speech is set small — the opening greeting is a whole paragraph.
  // Whichever arrived most recently wins: the interviewer does not reliably
  // call `show_on_screen` on every follow-up, and a candidate reading a frozen
  // question while a different one is being asked aloud is worse than reading
  // it small.
  const text = latest === "displayed" ? displayed : latest === "spoken" ? spoken : null;
  const isQuestion = latest === "displayed";

  if (!text && !code) {
    return (
      <div style={{ fontSize: 19, color: "var(--muted)", maxWidth: "30ch", textWrap: "pretty" }}>
        {session.presence === "idle" && !section
          ? "Connecting you to your interviewer…"
          : "Your interviewer is getting started. Nothing for you to do yet."}
      </div>
    );
  }

  return (
    <>
      {text && (
        <p
          style={{
            // Smaller when there is code underneath: the file is the thing to
            // read then, and a full-size question pushes it off the screen.
            // Without code this is the only thing on the pane and is sized to
            // be read across a room, not squinted at.
            fontSize: !isQuestion ? 19 : code ? 22 : 40,
            lineHeight: !isQuestion ? 1.6 : code ? 1.42 : 1.26,
            letterSpacing: !isQuestion || code ? "-.01em" : "-.022em",
            color: isQuestion ? "var(--ink)" : "var(--muted)",
            margin: code ? "0 0 22px" : 0,
            // A narrow measure on purpose: ~9 words a line is what makes a long
            // question scannable in one pass while it is being spoken.
            maxWidth: !isQuestion ? "46ch" : code ? "56ch" : "19ch",
            textWrap: "pretty",
          }}
        >
          {text}
        </p>
      )}

      {code && (
        <div style={{ border: "1px solid var(--line-strong)", background: "var(--surface)" }}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 16,
              padding: "8px 12px",
              borderBottom: "1px solid var(--line)",
            }}
          >
            <span
              style={{
                fontSize: 11,
                letterSpacing: ".12em",
                textTransform: "uppercase",
                color: "var(--muted)",
                flex: "none",
              }}
            >
              {code.language}
            </span>
            <span
              style={{
                fontSize: 11,
                color: "var(--muted)",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
              title={`${code.repository}/${code.path}`}
            >
              {code.repository}/{code.path}
            </span>
          </div>
          <pre
            style={{
              margin: 0,
              padding: "16px 14px",
              fontFamily: "ui-monospace,SFMono-Regular,Menlo,monospace",
              fontSize: 13.5,
              lineHeight: 1.75,
              overflow: "auto",
              maxHeight: "44vh",
              userSelect: "text",
            }}
          >
            <code>{code.content}</code>
          </pre>
        </div>
      )}
    </>
  );
}

/**
 * Whose turn it is, in words, directly under the orb.
 *
 * There used to be two of these: an ambient "Interviewer — listening" caption
 * on the presence pane and a separate turn bar under the question, both saying
 * the same thing in different words at opposite corners of the screen. This is
 * the only one now, and it sits with the orb because the orb is what changes
 * colour at the same moment.
 */
export function TurnLabel({ presence }: { presence: Session["presence"] }) {
  const yours = presence === "listening";
  const label = yours
    ? "Your turn — go ahead"
    : presence === "speaking"
      ? "Interviewer speaking"
      : presence === "wrapping"
        ? "Wrapping up"
        : "One moment…";

  return (
    <div
      role="status"
      aria-live="polite"
      style={{
        flex: "none",
        textAlign: "center",
        fontSize: yours ? 13 : 11,
        fontWeight: yours ? 600 : 400,
        letterSpacing: yours ? ".08em" : ".16em",
        textTransform: "uppercase",
        color: yours ? "var(--accent)" : "var(--muted)",
        transition: "color .4s ease",
      }}
    >
      {label}
    </div>
  );
}
