import { installIssueReporting } from "./issues";
import { lazy, Suspense, useEffect, useState } from "react";

import { auth, type Recruiter } from "./api";
import { Console } from "./console/Console";
import { SignIn } from "./console/SignIn";
import { Notice } from "./ui";

/**
 * Two apps behind one origin: the candidate's interview at /i/<token>, and the
 * recruiter console everywhere else.
 *
 * No router library for two routes. The candidate's path is also the only
 * place the invite token exists — it is never stored, so closing the tab and
 * reopening the emailed link is the whole recovery story.
 */
// Split out so the recruiter console does not download the WebRTC stack it
// will never use — it is the larger half of the bundle by some way.
const Candidate = lazy(() =>
  import("./candidate/Candidate").then((module) => ({ default: module.Candidate })),
);

function useDarkTheme(): boolean {
  const [dark, setDark] = useState(
    () => window.matchMedia("(prefers-color-scheme: dark)").matches,
  );
  useEffect(() => {
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const listener = (event: MediaQueryListEvent) => setDark(event.matches);
    query.addEventListener("change", listener);
    return () => query.removeEventListener("change", listener);
  }, []);
  return dark;
}

export function App() {
  const dark = useDarkTheme();
  const token = readInviteToken();

  useEffect(() => {
    installIssueReporting(token);
  }, [token]);

  useEffect(() => {
    // The body sits behind the app during load and on overscroll; without this
    // a dark interview flashes white at the edges.
    document.body.style.background = dark ? "#141312" : "#f3f2f2";
  }, [dark]);

  return (
    <div
      data-theme={dark ? "dark" : "light"}
      style={{
        background: "var(--bg)",
        color: "var(--ink)",
        fontFamily: "Archivo, system-ui, sans-serif",
        // Fixed rather than minimum: every screen scrolls inside its own pane,
        // and a live interview whose footer controls scroll off the bottom of
        // the page is one the candidate cannot leave.
        height: "100vh",
        overflow: "hidden",
        display: "flex",
        flexDirection: "column",
      }}
    >
      {token ? (
        <Suspense fallback={<Notice kicker="AI Interview Screening" title="Opening your interview…" />}>
          <Candidate token={token} dark={dark} />
        </Suspense>
      ) : (
        <RecruiterApp />
      )}
    </div>
  );
}

function RecruiterApp() {
  const [me, setMe] = useState<Recruiter | null>(null);
  const [checked, setChecked] = useState(false);

  const check = () =>
    auth
      .me()
      .then(setMe)
      .catch(() => setMe(null))
      .finally(() => setChecked(true));

  useEffect(() => {
    void check();
  }, []);

  if (!checked) return <Notice kicker="AI Interview Screening" title="Checking your session…" />;
  if (!me) return <SignIn />;
  return <Console me={me} onSignedOut={() => setMe(null)} />;
}

/** Matches ``candidate_url`` in the backend: /interview?t=<token>. */
function readInviteToken(): string | null {
  return new URLSearchParams(window.location.search).get("t");
}
