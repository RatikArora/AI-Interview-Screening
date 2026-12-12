import { useEffect, useRef, useState } from "react";

import type { Session } from "../live";
import { startOrb } from "../orb";
import { Rule } from "../ui";
import { Stage, TurnLabel } from "./Stage";

export function Live({
  session,
  roleTitle,
  candidateName,
  dark,
  onLeave,
}: {
  session: Session;
  roleTitle: string;
  candidateName: string;
  dark: boolean;
  onLeave: () => void;
}) {
  const [selfViewOn, setSelfViewOn] = useState(false);
  const [leaveOpen, setLeaveOpen] = useState(false);

  const section = session.section;
  const isCode = session.code != null;

  return (
    <div
      style={{
        flex: 1,
        display: "flex",
        flexDirection: "column",
        minHeight: 0,
        position: "relative",
      }}
    >
      <header
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "0 24px",
          height: 52,
          borderBottom: "2px solid var(--line-strong)",
          flex: "none",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 18 }}>
          <span style={{ fontSize: 11, letterSpacing: ".16em", textTransform: "uppercase" }}>
            AI Interview Screening
          </span>
          <span style={{ width: 1, height: 14, background: "var(--line)" }} />
          <span style={{ fontSize: 12, color: "var(--muted)" }}>
            {roleTitle} &middot; {candidateName}
          </span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          {session.connectionPoor && (
            <span
              style={{
                fontSize: 11,
                letterSpacing: ".1em",
                textTransform: "uppercase",
                border: "1px solid var(--line-strong)",
                padding: "4px 8px",
              }}
            >
              Connection unstable
            </span>
          )}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              border: "1px solid var(--line-strong)",
              padding: "5px 10px",
            }}
          >
            <span
              style={{
                width: 8,
                height: 8,
                background: "var(--accent)",
                borderRadius: "50%",
                animation: "recdot 2.6s ease-in-out infinite",
                flex: "none",
              }}
            />
            <span style={{ fontSize: 11, letterSpacing: ".1em", textTransform: "uppercase" }}>
              Recording &mdash; audio, video, transcript
            </span>
          </div>
        </div>
      </header>

      <div className="live-body" style={{ flex: 1, display: "flex", minHeight: 0 }}>
        <PresencePane session={session} dark={dark} slim={isCode} />

        <div
          style={{
            flex: 1,
            minWidth: 0,
            display: "flex",
            flexDirection: "column",
            minHeight: 0,
          }}
        >
          {/* Centred when the question stands alone, top-aligned once code is
              up. With the section heading, the caption strip and the turn bar
              all gone, a question pinned to the top of an otherwise empty pane
              read as a page that had failed to load the rest of itself. */}
          <div
            style={{
              flex: 1,
              minHeight: 0,
              overflow: "auto",
              padding: isCode ? "34px 40px" : "34px 48px",
              display: "flex",
              flexDirection: "column",
            }}
          >
            {/* `margin: auto` rather than `justifyContent: center`. Centring a
                flex item that overflows its scroll container clips the top of
                it and makes it unreachable — which is exactly what a paragraph
                of greeting did to this pane. */}
            <div style={{ width: "100%", margin: isCode ? 0 : "auto 0" }}>
              <Stage session={session} />
            </div>
          </div>

          {selfViewOn && <SelfView stream={session.localVideo} />}
        </div>
      </div>

      <footer
        style={{
          height: 56,
          flex: "none",
          borderTop: "2px solid var(--line-strong)",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "0 24px",
          gap: 24,
          overflowX: "auto",
          overflowY: "hidden",
          whiteSpace: "nowrap",
        }}
      >
        {/* Progress, with no label. How far along they are is worth knowing;
            which internal section it is called is not, and the mic meter that
            used to sit here said nothing the orb does not now say better. */}
        <div style={{ display: "flex", gap: 4, flex: "none" }} aria-label="Interview progress">
          {Array.from({ length: section?.total_sections ?? 4 }, (_, i) => (
            <div
              key={i}
              style={{
                width: 42,
                height: 3,
                background: "var(--ink)",
                opacity: section && i < section.section ? 0.75 : 0.15,
                transition: "opacity .5s ease",
              }}
            />
          ))}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 6, flex: "none" }}>
          <button
            onClick={() => setSelfViewOn((on) => !on)}
            className="btn btn-secondary"
            style={{ fontSize: 12, padding: "9px 14px", borderColor: "var(--line)" }}
          >
            {selfViewOn ? "Self-view on" : "Self-view off"}
          </button>
          <button
            onClick={() => setLeaveOpen(true)}
            className="btn btn-ghost"
            style={{ fontSize: 12, padding: "9px 10px" }}
          >
            Leave
          </button>
        </div>
      </footer>

      {leaveOpen && (
        <div
          role="dialog"
          aria-modal="true"
          style={{
            position: "absolute",
            inset: 0,
            background: "color-mix(in srgb,#141312 55%,transparent)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 24,
          }}
        >
          <div
            style={{
              background: "var(--bg)",
              border: "2px solid var(--line-strong)",
              maxWidth: 520,
              width: "100%",
              padding: "30px 32px",
            }}
          >
            <h3 style={{ fontSize: 24, letterSpacing: "-.01em", margin: "0 0 12px" }}>
              Leave the interview?
            </h3>
            <p
              style={{
                fontSize: 15,
                lineHeight: 1.6,
                color: "var(--muted)",
                margin: "0 0 24px",
                textWrap: "pretty",
              }}
            >
              The interview is not finished. If you leave now, the recording stops here and your
              recruiter sees a partial conversation. If you are having a technical problem, closing
              and rejoining resumes where you left off.
            </p>
            <Rule style={{ marginBottom: 20 }} />
            <div style={{ display: "flex", gap: 10 }}>
              <button
                onClick={() => setLeaveOpen(false)}
                className="btn btn-primary"
                style={{ fontSize: 14, padding: "13px 20px" }}
              >
                Stay in the interview
              </button>
              <button
                onClick={onLeave}
                className="btn btn-secondary"
                style={{ fontSize: 14, padding: "13px 20px" }}
              >
                Leave now
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function PresencePane({
  session,
  dark,
  slim,
}: {
  session: Session;
  dark: boolean;
  slim: boolean;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useRef({ presence: session.presence, dark });
  state.current = { presence: session.presence, dark };

  useEffect(() => {
    if (!canvas.current) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    return startOrb(canvas.current, () => ({
      presence: state.current.presence,
      env: session.levels.env,
      mic: session.levels.mic,
      dark: state.current.dark,
      reduced,
    }));
  }, [session.levels]);

  return (
    <div
      className="live-presence"
      style={{
        borderRight: "2px solid var(--line-strong)",
        display: "flex",
        flexDirection: "column",
        minHeight: 0,
        // The pane yields most of its width the moment code is on screen: the
        // candidate is reading now, not watching.
        transition: "flex-basis 900ms cubic-bezier(.4,0,.2,1)",
        flex: "none",
        // 48%, not the 56% it used to take. The question is the thing being
        // read now that the section heading and caption strip are gone, and an
        // orb occupying more than half the screen made it the subject instead.
        flexBasis: slim ? 132 : "48%",
      }}
    >
      {/* The label sits directly under the orb, in flow, because they are one
          signal: the colour change and the words arrive together. Pinned to the
          bottom of the pane it read as an unrelated status line. */}
      <div
        style={{
          flex: 1,
          minHeight: 0,
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          // The canvas is deliberately shorter than the pane: the orb is drawn
          // well inside its own box, so a full-height canvas left the label
          // stranded a hundred pixels below anything visible.
          gap: 10,
          padding: "0 20px",
        }}
      >
        <canvas
          ref={canvas}
          style={{ width: "100%", height: "58%", flex: "none", display: "block" }}
          aria-hidden="true"
        />
        <TurnLabel presence={session.presence} />
      </div>
    </div>
  );
}

function SelfView({ stream }: { stream: MediaStream | null }) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (video.current) video.current.srcObject = stream;
  }, [stream]);

  return (
    <div
      style={{
        borderTop: "1px solid var(--line)",
        padding: "12px 40px 14px",
        flex: "none",
        display: "flex",
        alignItems: "center",
        gap: 14,
      }}
    >
      <video
        ref={video}
        autoPlay
        playsInline
        muted
        style={{
          width: 112,
          height: 63,
          objectFit: "cover",
          background: "var(--surface)",
          border: "1px solid var(--line)",
          flex: "none",
        }}
      />
      <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.5 }}>
        Your camera, visible only to you.
      </div>
    </div>
  );
}
