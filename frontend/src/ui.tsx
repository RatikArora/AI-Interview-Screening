import { useEffect, useRef } from "react";

export function Kicker({ children, style }: { children: React.ReactNode; style?: React.CSSProperties }) {
  return (
    <div className="kicker" style={style}>
      {children}
    </div>
  );
}

export function Rule({ style }: { style?: React.CSSProperties }) {
  return <div style={{ height: 2, background: "var(--line-strong)", ...style }} />;
}

/**
 * A live level meter, animated outside React for the same reason as the orb.
 *
 * The bars are shaped toward the centre and given their own phase so the field
 * reads as a voice rather than as a bar chart, but the height is the real
 * level: silence is flat, and that is the whole point of showing it before the
 * interview starts.
 */
export function MicBars({
  read,
  count = 28,
  style,
}: {
  read: () => number;
  count?: number;
  style?: React.CSSProperties;
}) {
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let raf = 0;
    let t = 0;
    let last = 0;
    let smoothed = 0;

    const frame = (ts: number) => {
      raf = requestAnimationFrame(frame);
      const dt = Math.min(64, ts - (last || ts)) / 1000;
      last = ts;
      t += dt;
      smoothed += (read() - smoothed) * Math.min(1, dt * 11);

      const bars = container.current?.children;
      if (!bars) return;
      for (let i = 0; i < bars.length; i++) {
        const bar = bars[i] as HTMLElement;
        const centre = 1 - Math.abs((i % count) / (count - 1) - 0.5) * 1.7;
        const v = Math.max(
          0.06,
          smoothed * centre * (0.7 + 0.6 * Math.abs(Math.sin(i * 1.7 + t * 6))),
        );
        bar.style.height = `${(Math.min(1, v) * 100).toFixed(1)}%`;
        bar.style.opacity = (0.22 + Math.min(1, v) * 0.55).toFixed(2);
      }
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [read, count]);

  return (
    <div
      ref={container}
      aria-label="Live microphone level"
      style={{ display: "flex", gap: 3, alignItems: "flex-end", ...style }}
    >
      {Array.from({ length: count }, (_, i) => (
        <div key={i} style={{ flex: 1, background: "var(--ink)", height: "8%", opacity: 0.25 }} />
      ))}
    </div>
  );
}

export function NumberedRows({
  rows,
}: {
  rows: { n: string; title: string; body: string }[];
}) {
  return (
    <>
      {rows.map((row) => (
        <div
          key={row.n}
          style={{
            display: "grid",
            gridTemplateColumns: "28px 1fr",
            gap: 16,
            padding: "20px 0",
            borderBottom: "1px solid var(--line)",
          }}
        >
          <div style={{ fontSize: 12, color: "var(--muted)", paddingTop: 3 }}>{row.n}</div>
          <div>
            <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 4 }}>{row.title}</div>
            <div
              style={{
                fontSize: 14,
                lineHeight: 1.55,
                color: "var(--muted)",
                maxWidth: "46ch",
                textWrap: "pretty",
              }}
            >
              {row.body}
            </div>
          </div>
        </div>
      ))}
    </>
  );
}

/** Full-bleed centred message, for the states that are only a sentence. */
export function Notice({ kicker, title, children }: { kicker: string; title: string; children?: React.ReactNode }) {
  return (
    <div style={{ flex: 1, display: "flex", alignItems: "center", padding: "0 12vw" }}>
      <div style={{ maxWidth: 620 }}>
        <Kicker style={{ marginBottom: 18 }}>{kicker}</Kicker>
        <h1 style={{ fontSize: 40, lineHeight: 1.1, letterSpacing: "-.02em", margin: "0 0 18px" }}>
          {title}
        </h1>
        {children}
      </div>
    </div>
  );
}
