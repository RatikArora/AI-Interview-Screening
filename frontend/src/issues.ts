/**
 * Browser-side issue reporting.
 *
 * One entry point, `reportIssue`, used by the candidate flow and by the global
 * error handlers. Which endpoint it hits is decided once at app mount: a page
 * opened with an invite token reports as the candidate, anything else as the
 * recruiter console. Reporting must never break the page, so every failure
 * path here is swallowed.
 */
import { candidate, recruiter } from "./api";

const MAX_MESSAGE = 500;
const DEDUPE_MS = 30_000;

type Sink = (kind: string, message: string) => Promise<void>;

let sink: Sink | null = null;
const recent = new Map<string, number>();

export function reportIssue(kind: string, detail: unknown): void {
  if (!sink) return;
  const raw = detail instanceof Error ? detail.message || detail.name : String(detail ?? "");
  const message = raw.slice(0, MAX_MESSAGE);
  const key = `${kind}\u0000${message}`;
  const now = Date.now();
  const last = recent.get(key);
  if (last !== undefined && now - last < DEDUPE_MS) return;
  recent.set(key, now);
  // Keep the map from growing without bound on a page that errors in a loop.
  if (recent.size > 100) {
    for (const [k, at] of recent) if (now - at >= DEDUPE_MS) recent.delete(k);
  }
  void sink(kind, message).catch(() => undefined);
}

let installed = false;

/** Idempotent. `token` is the invite token on the candidate page, else null. */
export function installIssueReporting(token: string | null): void {
  if (installed) return;
  installed = true;
  const kind = token ? "browser_error" : "console_error";
  sink = token
    ? (k, m) => candidate.reportIssue(token, k, m)
    : (k, m) => recruiter.reportIssue(k, m);

  window.addEventListener("error", (event) => {
    reportIssue(kind, event.error ?? event.message);
  });
  window.addEventListener("unhandledrejection", (event) => {
    reportIssue(kind, event.reason ?? "unhandled promise rejection");
  });
}
