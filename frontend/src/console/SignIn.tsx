import { useEffect, useState } from "react";

import { auth } from "../api";

/**
 * Google Workspace, and nothing else.
 *
 * There is deliberately no password field and no email field. The backend has
 * no password to check, and a box that accepts anything is worse than no box at
 * all — it tells someone their input was verified when nothing verified it.
 *
 * There used to be an email form here, shown while the server reported `local`.
 * It is gone rather than hidden: a laptop is where real candidate transcripts
 * get read, and "I am ratik@example.com" was the whole of the authentication.
 * Google proves both that the person owns the address and that it belongs to
 * the Workspace, which is the only claim worth acting on.
 *
 * No `onSignedIn` callback either. Google returns through a full-page redirect,
 * so this component is unmounted by the time a session exists; the app re-checks
 * on mount, and a callback here could only ever have been dead code.
 */
export function SignIn() {
  const [mode, setMode] = useState<{ google: boolean; domain: string } | null>(null);

  useEffect(() => {
    void auth
      .mode()
      .then(setMode)
      // A server we cannot reach is not a server with sign-in configured. Say so,
      // rather than rendering a button that leads somewhere dead.
      .catch(() => setMode({ google: false, domain: "example.com" }));
  }, []);

  return (
    <div style={{ flex: 1, display: "grid", gridTemplateColumns: "1fr 1fr", minHeight: 0 }}>
      <div
        style={{
          background: "var(--accent)",
          color: "var(--bg)",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          padding: "44px 48px",
        }}
      >
        <div style={{ fontSize: 11, letterSpacing: ".16em", textTransform: "uppercase" }}>
          AI Interview Screening
        </div>
        <h1
          style={{
            fontSize: 52,
            lineHeight: 1.02,
            letterSpacing: "-.025em",
            margin: 0,
            maxWidth: "14ch",
          }}
        >
          Interviews that a person still decides.
        </h1>
        <div style={{ fontSize: 12, opacity: 0.85, maxWidth: "40ch", lineHeight: 1.55 }}>
          Recruiter console. Upload résumés, send interview links, read the conversation afterwards.
        </div>
      </div>

      <div
        style={{
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          padding: "0 8vw",
        }}
      >
        <div className="kicker" style={{ marginBottom: 10 }}>
          Sign in
        </div>
        <h2 style={{ fontSize: 28, letterSpacing: "-.02em", margin: "0 0 26px" }}>
          Recruiter console
        </h2>

        {mode === null && <div style={{ fontSize: 13, color: "var(--muted)" }}>One moment…</div>}

        {mode?.google && (
          <>
            <a
              href="/api/v1/auth/google/start"
              className="btn btn-primary"
              style={{
                justifyContent: "flex-start",
                fontSize: 14,
                padding: "14px 20px",
                textDecoration: "none",
              }}
            >
              Continue with Google
            </a>
            <div style={{ fontSize: 13, color: "var(--muted)", marginTop: 12 }}>
              {mode.domain
                ? `Your ${mode.domain} Workspace account. Nothing to set up.`
                : "Any Google account (local development)."}
            </div>
          </>
        )}

        {mode && !mode.google && (
          <div style={{ fontSize: 13, color: "var(--muted)", textWrap: "pretty" }}>
            Google sign-in is not configured on this server yet. Set the OAuth client id and secret,
            and add the redirect URI to the client. There is no other way in.
          </div>
        )}
      </div>
    </div>
  );
}
