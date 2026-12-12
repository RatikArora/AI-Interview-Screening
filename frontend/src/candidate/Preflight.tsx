import { useCallback, useEffect, useRef, useState } from "react";

import type { ConsentTerms } from "../api";
import {
  browserName,
  createLevelMeter,
  measureRoundTrip,
  type DeviceCheck,
  type LevelMeter,
} from "../media";
import { Kicker, MicBars, Rule } from "../ui";

// A device label is whatever the driver says it is, and some are very long.
const TRUNCATE = {
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
} as const;

export function Preflight({
  devices,
  terms,
  busy,
  error,
  onAccept,
  onDecline,
}: {
  devices: DeviceCheck;
  terms: ConsentTerms;
  busy: boolean;
  error: string | null;
  onAccept: () => void;
  onDecline: () => void;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const meter = useRef<LevelMeter | null>(null);
  const [roundTrip, setRoundTrip] = useState<number | null>(null);

  useEffect(() => {
    if (video.current) video.current.srcObject = devices.stream;
  }, [devices.stream]);

  // The meter is created and destroyed by the same effect on purpose. Held in
  // state or in a ref initialiser instead, StrictMode's simulated unmount
  // closes the AudioContext and nothing ever opens another — the bars then sit
  // flat on a microphone that works perfectly.
  useEffect(() => {
    const current = createLevelMeter(devices.stream);
    meter.current = current;
    return () => {
      meter.current = null;
      current.close();
    };
  }, [devices.stream]);

  useEffect(() => {
    void measureRoundTrip().then(setRoundTrip);
  }, []);

  const level = useCallback(() => meter.current?.level() ?? 0, []);

  return (
    <div
      className="pane-split"
      style={{
        flex: 1,
        display: "grid",
        gridTemplateColumns: "minmax(0,1fr) 520px",
        minHeight: 0,
      }}
    >
      <div
        style={{
          borderRight: "2px solid var(--line-strong)",
          padding: "36px 44px",
          display: "flex",
          flexDirection: "column",
          minHeight: 0,
          overflow: "auto",
        }}
      >
        <Kicker style={{ marginBottom: 8 }}>Step 1 of 2 &middot; Device check</Kicker>
        <h2 style={{ fontSize: 30, letterSpacing: "-.02em", margin: "0 0 6px" }}>
          Let&rsquo;s make sure you can be heard
        </h2>
        <p style={{ fontSize: 15, color: "var(--muted)", margin: "0 0 26px", maxWidth: "52ch" }}>
          Fix anything here rather than during the interview. Nothing is recorded on this screen.
        </p>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 28, alignItems: "start" }}>
          <div>
            <DeviceHeading label="Microphone" state="Detected" />
            <div style={{ fontSize: 14, marginBottom: 14, ...TRUNCATE }} title={devices.microphoneLabel}>
              {devices.microphoneLabel}
            </div>
            <MicBars read={level} style={{ height: 34 }} />
            <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 10 }}>
              Say something &mdash; the bars should move.
            </div>
          </div>
          <div>
            <DeviceHeading label="Camera" state="Detected" />
            <div
              style={{
                aspectRatio: "4 / 3",
                maxWidth: 320,
                background: "var(--surface)",
                border: "1px solid var(--line)",
                position: "relative",
                overflow: "hidden",
              }}
            >
              <video
                ref={video}
                autoPlay
                playsInline
                muted
                style={{ width: "100%", height: "100%", objectFit: "cover" }}
              />
              <div
                style={{
                  position: "absolute",
                  left: 8,
                  bottom: 8,
                  fontSize: 10,
                  letterSpacing: ".12em",
                  textTransform: "uppercase",
                  color: "var(--muted)",
                  background: "var(--bg)",
                  padding: "2px 6px",
                }}
              >
                Preview &middot; not recording
              </div>
            </div>
            <div
              style={{ fontSize: 12, color: "var(--muted)", marginTop: 10, ...TRUNCATE }}
              title={devices.cameraLabel}
            >
              {devices.cameraLabel}
            </div>
          </div>
        </div>

        <Rule style={{ margin: "30px 0 22px" }} />

        <div
          style={{
            fontSize: 11,
            letterSpacing: ".14em",
            textTransform: "uppercase",
            marginBottom: 14,
          }}
        >
          Connection
        </div>
        <div style={{ display: "flex", gap: 40 }}>
          <div>
            <div style={{ fontSize: 20 }}>{roundTrip === null ? "Checking" : "Stable"}</div>
            <div style={{ fontSize: 12, color: "var(--muted)" }}>
              {roundTrip === null ? "Measuring round trip" : `Round trip ${roundTrip} ms`}
            </div>
          </div>
          <div>
            <div style={{ fontSize: 20 }}>{browserName()}</div>
            <div style={{ fontSize: 12, color: "var(--muted)" }}>Supported browser</div>
          </div>
        </div>
      </div>

      <div
        style={{
          padding: "36px 40px",
          display: "flex",
          flexDirection: "column",
          minHeight: 0,
          overflow: "auto",
        }}
      >
        <Kicker style={{ marginBottom: 8 }}>Step 2 of 2 &middot; Consent</Kicker>
        <h3 style={{ fontSize: 22, letterSpacing: "-.01em", margin: "0 0 18px" }}>
          {terms.headline}
        </h3>
        {terms.points.map((point) => (
          <div
            key={point}
            style={{
              padding: "14px 0",
              borderTop: "1px solid var(--line)",
              fontSize: 14,
              lineHeight: 1.5,
              textWrap: "pretty",
            }}
          >
            {point}
          </div>
        ))}
        <div
          style={{
            borderTop: "1px solid var(--line)",
            borderBottom: "2px solid var(--line-strong)",
            padding: "14px 0",
            fontSize: 13,
            lineHeight: 1.55,
            color: "var(--muted)",
            textWrap: "pretty",
          }}
        >
          A person on the hiring team reviews the recording and decides. The interview itself is conducted
          by an automated interviewer asking questions a human wrote. It does not score you.
        </div>

        {error && (
          <div style={{ marginTop: 18, fontSize: 13, color: "var(--accent)", textWrap: "pretty" }}>
            {error}
          </div>
        )}

        <div
          style={{
            marginTop: "auto",
            paddingTop: 26,
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          <button
            onClick={onAccept}
            disabled={busy}
            className="btn btn-primary"
            style={{ justifyContent: "flex-start", fontSize: 14, padding: "15px 20px" }}
          >
            {busy ? "Connecting…" : "I agree to be recorded — start the interview"}
          </button>
          <button
            onClick={onDecline}
            disabled={busy}
            className="btn btn-secondary"
            style={{ justifyContent: "flex-start", fontSize: 14, padding: "15px 20px" }}
          >
            I do not agree &mdash; don&rsquo;t start
          </button>
          <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
            Either choice is fine and takes one click. Declining ends the session and notifies the
            recruiter; it is not held against you.
          </div>
        </div>
      </div>
    </div>
  );
}

function DeviceHeading({ label, state }: { label: string; state: string }) {
  return (
    <div
      style={{
        display: "flex",
        justifyContent: "space-between",
        alignItems: "baseline",
        paddingBottom: 8,
        borderBottom: "2px solid var(--line-strong)",
        marginBottom: 14,
      }}
    >
      <span style={{ fontSize: 11, letterSpacing: ".14em", textTransform: "uppercase" }}>
        {label}
      </span>
      <span style={{ fontSize: 11, color: "var(--muted)" }}>{state}</span>
    </div>
  );
}
