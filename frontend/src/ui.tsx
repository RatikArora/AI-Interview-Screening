import { useEffect, useId, useRef, useState } from "react";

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
      role="img"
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

/** Searchable single choice. Replaces native <select>, whose OS menu ignores the theme. */
export function Picker({
  value,
  options,
  onChange,
  allLabel,
  placeholder = "Search…",
  label,
}: {
  value: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
  allLabel?: string;
  placeholder?: string;
  label: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const needle = query.trim().toLowerCase();
  const all = allLabel === undefined ? [] : [{ value: "", label: allLabel }];
  const items = [...all, ...options].filter(
    (item) => !needle || item.label.toLowerCase().includes(needle),
  );
  const current = options.find((item) => item.value === value)?.label ?? allLabel ?? "";

  const pick = (next: string) => {
    onChange(next);
    setOpen(false);
    setQuery("");
  };

  return (
    <div ref={root} className="picker">
      <button
        type="button"
        className="input picker-button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={label}
        title={current}
        onClick={() => {
          setOpen(!open);
          setCursor(0);
        }}
      >
        <span className="picker-value">{current}</span>
        <span aria-hidden style={{ color: "var(--muted)" }}>▾</span>
      </button>
      {open && (
        <div className="picker-pop">
          <input
            autoFocus
            className="input"
            value={query}
            placeholder={placeholder}
            onChange={(event) => {
              setQuery(event.target.value);
              setCursor(0);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown") {
                event.preventDefault();
                setCursor((c) => Math.min(items.length - 1, c + 1));
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                setCursor((c) => Math.max(0, c - 1));
              } else if (event.key === "Enter" && items[cursor]) {
                event.preventDefault();
                pick(items[cursor].value);
              } else if (event.key === "Escape") {
                event.stopPropagation();
                setOpen(false);
              }
            }}
            style={{ fontSize: 13, padding: "8px 10px", border: "none", borderBottom: "1px solid var(--line)" }}
          />
          <div role="listbox" className="picker-list">
            {items.length === 0 && <div className="picker-empty">No match</div>}
            {items.map((item, index) => (
              <div
                key={item.value || "__all"}
                role="option"
                aria-selected={item.value === value}
                data-active={index === cursor}
                title={item.label}
                className="picker-option"
                onMouseEnter={() => setCursor(index)}
                onMouseDown={(event) => {
                  event.preventDefault();
                  pick(item.value);
                }}
              >
                {item.label}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * Shared overlay for dialogs and the candidate drawer. Esc or a click on the
 * backdrop closes it, and focus goes back to whatever opened it.
 */
export function Modal({
  label,
  onClose,
  children,
  variant = "center",
  role = "dialog",
  describedBy,
}: {
  label: string;
  onClose: () => void;
  children: React.ReactNode;
  variant?: "center" | "drawer";
  role?: "dialog" | "alertdialog";
  describedBy?: string;
}) {
  // A ref, so a parent passing a fresh onClose each render does not re-run the effect.
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close.current();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      opener?.focus?.();
    };
  }, []);

  const drawer = variant === "drawer";
  return (
    <div
      role={role}
      aria-modal="true"
      aria-label={label}
      aria-describedby={describedBy}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        background: "var(--scrim)",
        display: "flex",
        alignItems: drawer ? "stretch" : "center",
        justifyContent: drawer ? "flex-end" : "center",
        padding: drawer ? 0 : 24,
        zIndex: 30,
      }}
    >
      {children}
    </div>
  );
}

/** A themed yes/no dialog, in place of window.confirm. Esc or a click outside cancels. */
export function ConfirmDialog({
  title,
  body,
  confirmLabel,
  cancelLabel = "Cancel",
  onConfirm,
  onCancel,
}: {
  title: string;
  body: string;
  confirmLabel: string;
  cancelLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const bodyId = useId();
  return (
    <Modal label={title} onClose={onCancel} role="alertdialog" describedBy={bodyId}>
      <div
        style={{
          background: "var(--bg)",
          border: "2px solid var(--line-strong)",
          maxWidth: 480,
          width: "100%",
          padding: "26px 28px",
        }}
      >
        <h3 style={{ fontSize: 20, letterSpacing: "-.01em", margin: "0 0 10px" }}>{title}</h3>
        <p id={bodyId} style={{ fontSize: 14, lineHeight: 1.6, color: "var(--muted)", margin: "0 0 22px" }}>
          {body}
        </p>
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
          <button autoFocus onClick={onCancel} className="btn btn-secondary" style={{ fontSize: 13 }}>
            {cancelLabel}
          </button>
          <button onClick={onConfirm} className="btn btn-primary" style={{ fontSize: 13 }}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function ErrorText({ children, style }: { children: React.ReactNode; style?: React.CSSProperties }) {
  return (
    <div role="alert" style={{ color: "var(--accent)", fontSize: 13, ...style }}>
      {children}
    </div>
  );
}

/** Props that make a clickable non-button element reachable and operable by keyboard. */
export function asButton(onActivate: () => void) {
  return {
    role: "button" as const,
    tabIndex: 0,
    onClick: onActivate,
    onKeyDown: (event: React.KeyboardEvent) => {
      if (event.target !== event.currentTarget) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        onActivate();
      }
    },
  };
}
