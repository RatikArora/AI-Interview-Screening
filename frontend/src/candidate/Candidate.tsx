import { useCallback, useEffect, useState } from "react";

import { ApiError, candidate, type ConsentTerms, type InterviewStatus } from "../api";
import { useInterviewSession } from "../live";
import { reportIssue } from "../issues";
import { isSupported, MicrophoneUnavailable, PermissionDenied, requestDevices, stopStream, type DeviceCheck } from "../media";
import { Notice } from "../ui";
import { Declined, Ended, Reconnecting } from "./Interstitials";
import { Live } from "./Live";
import { Lobby } from "./Lobby";
import { Preflight } from "./Preflight";

type Screen = "loading" | "blocked" | "lobby" | "preflight" | "declined" | "live" | "ended";

export function Candidate({ token, dark }: { token: string; dark: boolean }) {
  const [screen, setScreen] = useState<Screen>("loading");
  const [status, setStatus] = useState<InterviewStatus | null>(null);
  const [terms, setTerms] = useState<ConsentTerms | null>(null);
  const [devices, setDevices] = useState<DeviceCheck | null>(null);
  const [connection, setConnection] = useState<{ url: string; token: string } | null>(null);
  const [blocked, setBlocked] = useState<{ title: string; body: string } | null>(null);
  const [consentError, setConsentError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const session = useInterviewSession(connection, { camera: true });

  useEffect(() => {
    if (!isSupported()) {
      setBlocked({
        title: "This browser cannot run the interview.",
        body: "Please open this link in an up-to-date Chrome, Edge, Firefox or Safari. Nothing has been lost — the link still works.",
      });
      setScreen("blocked");
      return;
    }

    void (async () => {
      try {
        const [loaded, consentTerms] = await Promise.all([
          candidate.status(token),
          candidate.consentTerms(),
        ]);
        setStatus(loaded);
        setTerms(consentTerms);
        setScreen(loaded.consent_declined ? "declined" : "lobby");
      } catch (error) {
        setBlocked({
          title: "This interview link cannot be opened.",
          body:
            error instanceof ApiError
              ? error.detail
              : "Something went wrong loading this page. Please try again in a moment.",
        });
        setScreen("blocked");
      }
    })();
  }, [token]);

  // Released the moment LiveKit takes over: the pre-flight capture and the
  // published track are two separate holds on the same microphone, and leaving
  // both open shows the candidate two recording indicators.
  useEffect(() => {
    if (connection && devices) {
      stopStream(devices.stream);
      setDevices(null);
    }
  }, [connection, devices]);

  const openPreflight = useCallback(async () => {
    setConsentError(null);
    try {
      setDevices(await requestDevices());
      setScreen("preflight");
    } catch (error) {
      if (error instanceof PermissionDenied) {
        // Refusing the browser's own prompt is a decline. It is recorded as
        // one so the recruiter follows up, rather than the candidate simply
        // never appearing.
        void candidate.decline(token, terms?.version ?? "").catch(() => undefined);
        setScreen("declined");
        return;
      }
      if (error instanceof MicrophoneUnavailable) {
        // A device problem, not a decision: nothing is recorded as a decline.
        setConsentError(error.message);
        return;
      }
      throw error;
    }
  }, [token, terms]);

  const accept = useCallback(async () => {
    if (!terms) return;
    setBusy(true);
    setConsentError(null);
    try {
      await candidate.accept(token, terms.version);
      const joined = await candidate.join(token).catch((error: unknown) => {
        reportIssue("join_failed", error);
        throw error;
      });
      setConnection({ url: joined.livekit_url, token: joined.token });
      setScreen("live");
    } catch (error) {
      setConsentError(
        error instanceof ApiError ? error.detail : "Could not start the interview. Please try again.",
      );
    } finally {
      setBusy(false);
    }
  }, [token, terms]);

  const decline = useCallback(async () => {
    if (!terms) return;
    setBusy(true);
    // The backend answers a decline with a 4xx carrying the message the
    // candidate should read — it is a refusal to start, not a failure.
    await candidate.decline(token, terms.version).catch(() => undefined);
    stopStream(devices?.stream ?? null);
    setDevices(null);
    setBusy(false);
    setScreen("declined");
  }, [token, terms, devices]);

  const requestCopy = useCallback(
    () =>
      candidate
        .requestRecordingCopy(token)
        .then((response) => response.message)
        .catch(() =>
          "We could not log that request just now. Please reply to your recruiter's email and ask them directly.",
        ),
    [token],
  );

  if (screen === "loading") {
    return <Notice kicker="AI Interview Screening" title="Opening your interview…" />;
  }

  if (screen === "blocked" && blocked) {
    return (
      <Notice kicker="AI Interview Screening" title={blocked.title}>
        <p style={{ fontSize: 16, lineHeight: 1.65, color: "var(--muted)", maxWidth: "52ch" }}>
          {blocked.body}
        </p>
      </Notice>
    );
  }

  if (screen === "declined") {
    return <Declined onBack={() => void openPreflight()} />;
  }

  if (screen === "live" && status) {
    if (session.phase === "reconnecting") {
      return (
        <Reconnecting
          section={session.section}
          answered={session.answered}
          onLeave={() => {
            session.leave();
            setScreen("ended");
          }}
        />
      );
    }
    if (session.phase === "ended" && session.error) {
      return <Notice kicker="AI Interview Screening" title={session.error} />;
    }
    if (session.phase === "ended") {
      return <Ended onRequestCopy={requestCopy} />;
    }
    return (
      <Live
        session={session}
        roleTitle={status.role_title}
        candidateName={status.candidate_name}
        dark={dark}
        onLeave={() => {
          session.leave();
          setScreen("ended");
        }}
      />
    );
  }

  if (screen === "ended") {
    return <Ended onRequestCopy={requestCopy} />;
  }

  if (screen === "preflight" && devices && terms) {
    return (
      <Preflight
        devices={devices}
        terms={terms}
        busy={busy}
        error={consentError}
        onAccept={() => void accept()}
        onDecline={() => void decline()}
      />
    );
  }

  if (status) {
    return <Lobby status={status} onStart={() => void openPreflight()} />;
  }

  return <Notice kicker="AI Interview Screening" title="Opening your interview…" />;
}
