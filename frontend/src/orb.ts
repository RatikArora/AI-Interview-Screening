/**
 * The interviewer's presence, drawn on a canvas.
 *
 * There is no avatar and no face on purpose — a synthetic face invites the
 * candidate to read expressions that mean nothing. This is a soft blob whose
 * motion says only what is true: who is talking, and how loudly.
 *
 * It is deliberately outside React. The shape changes every frame and the DOM
 * does not, so a re-render loop at 60fps would buy nothing and cost a lot on
 * the machine that is also encoding video.
 */

export type Presence = "idle" | "speaking" | "listening" | "wrapping";

export interface OrbState {
  presence: Presence;
  /** The interviewer's own output level, 0..1 — drives the speaking motion. */
  env: number;
  /** The candidate's microphone level, 0..1 — drives the listening motion. */
  mic: number;
  dark: boolean;
  reduced: boolean;
}

// The accent, calmed for a large soft field.
//
// `--accent` (#ec3013) is sized for a 10px recording dot and a 2px focus ring.
// At the size of the orb that same red reads as an alarm, and it would be
// competing with the actual recording indicator in the header. Pulled toward
// the ink and desaturated, it lands as warm ink — which is what "your turn"
// should feel like.
const ACCENT: Record<"light" | "dark", [number, number, number]> = {
  light: [176, 78, 58],
  dark: [206, 106, 86],
};

export function startOrb(canvas: HTMLCanvasElement, read: () => OrbState): () => void {
  let raf = 0;
  let last = 0;
  let t = 0;
  // Smoothed followers. The analyser gives a value per frame that is honest
  // but jittery; the eye reads the jitter as noise rather than as speech.
  let env = 0;
  let mic = 0;
  // 0 while the interviewer holds the floor, 1 once it is listening. Crossfaded
  // rather than switched: an instant colour change reads as a state machine,
  // and this is meant to read as someone stopping to let you talk.
  let tint = 0;

  const frame = (ts: number) => {
    raf = requestAnimationFrame(frame);
    const dt = Math.min(64, ts - (last || ts)) / 1000;
    last = ts;

    const state = read();
    t += dt;
    // Attack faster than release, the way a level meter does: speech onsets
    // should be visible immediately, and the tail should not flicker.
    env += (state.env - env) * Math.min(1, dt * (state.env > env ? 26 : 9));
    mic += (state.mic - mic) * Math.min(1, dt * 11);

    const wantsTint = state.presence === "listening" ? 1 : 0;
    // Reduced motion still gets the colour and the hollow core — they carry the
    // meaning — just arriving at once instead of over 0.4s.
    tint = state.reduced ? wantsTint : tint + (wantsTint - tint) * Math.min(1, dt * 6);

    draw(
      canvas,
      state,
      t,
      state.reduced ? (state.presence === "speaking" ? 0.65 : 0) : env,
      mic,
      tint,
    );
  };

  raf = requestAnimationFrame(frame);
  return () => cancelAnimationFrame(raf);
}

function draw(
  canvas: HTMLCanvasElement,
  state: OrbState,
  t: number,
  env: number,
  micLevel: number,
  tint: number,
): void {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;

  const dpr = Math.min(2, window.devicePixelRatio || 1);
  if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const [nr, ng, nb]: [number, number, number] = state.dark ? [240, 238, 236] : [32, 30, 29];
  const [ar, ag, ab] = state.dark ? ACCENT.dark : ACCENT.light;
  const mix = (from: number, to: number) => Math.round(from + (to - from) * tint);
  const ink = `${mix(nr, ar)},${mix(ng, ag)},${mix(nb, ab)}`;
  const { presence, reduced } = state;
  const slim = width < 240;
  const base = Math.min(width, height) * (slim ? 0.26 : 0.21);

  // While listening the orb leans toward the candidate and responds to their
  // voice rather than to nothing — the visible difference between a thing that
  // is waiting and a thing that is hearing you.
  const lean = presence === "listening" ? micLevel : 0;
  const cx = width / 2 + (slim ? 0 : lean * 10);
  const cy = height / 2;

  let amp: number;
  let speed: number;
  let scale: number;
  let tilt = 0;
  if (presence === "idle") {
    amp = 0.018;
    speed = 0.16;
    scale = 1 + Math.sin(t * 0.55) * 0.014;
  } else if (presence === "speaking") {
    amp = 0.03 + env * 0.085;
    speed = 0.55;
    scale = 1 + env * 0.06;
  } else if (presence === "listening") {
    amp = 0.024 + lean * 0.02;
    speed = 0.22;
    scale = 1.02 + lean * 0.03;
    tilt = lean * 0.02;
  } else {
    amp = 0.016;
    speed = 0.12;
    scale = 0.9 + Math.sin(t * 0.3) * 0.008;
  }
  if (reduced) {
    amp = presence === "speaking" ? 0.06 : presence === "listening" ? 0.03 : 0.012;
    speed = 0;
    scale = presence === "wrapping" ? 0.9 : 1;
  }

  const tt = reduced ? 0 : t * speed;

  // One blob drawn three times at decreasing radius, so the edge reads as
  // translucent without any blur filter.
  const layers = [
    { r: 1.0, a: state.dark ? 0.13 : 0.1, ph: 0.0, k: 1.0 },
    { r: 0.86, a: state.dark ? 0.15 : 0.11, ph: 2.1, k: 0.8 },
    { r: 0.7, a: state.dark ? 0.2 : 0.14, ph: 4.3, k: 0.6 },
  ];
  for (const [index, layer] of layers.entries()) {
    // The core hollows out as the orb hands over: the innermost fill drains
    // while its outline strengthens. Colour alone reads as a mood change;
    // emptying out reads as making room for someone else to speak.
    const innermost = index === layers.length - 1;
    const fillAlpha = layer.a * (innermost ? 1 - 0.72 * tint : 1);
    const strokeAlpha = layer.a * 1.5 * (1 + (innermost ? 1.9 : 0.5) * tint);

    ctx.beginPath();
    const radius = base * 1.28 * layer.r * scale;
    const steps = 140;
    for (let i = 0; i <= steps; i++) {
      const a = (i / steps) * Math.PI * 2;
      const d =
        1 +
        Math.sin(a * 2 + tt * 1.7 + layer.ph) * amp * layer.k +
        Math.sin(a * 3 - tt * 1.1 + layer.ph * 1.7) * amp * 0.8 * layer.k +
        Math.sin(a * 5 + tt * 2.3 + layer.ph * 0.6) * amp * 0.45 * layer.k;
      const x = cx + Math.cos(a) * radius * d * (1 + tilt);
      const y = cy + Math.sin(a) * radius * d * 0.97;
      if (i) ctx.lineTo(x, y);
      else ctx.moveTo(x, y);
    }
    ctx.closePath();
    ctx.fillStyle = `rgba(${ink},${fillAlpha.toFixed(3)})`;
    ctx.fill();
    ctx.strokeStyle = `rgba(${ink},${strokeAlpha.toFixed(3)})`;
    ctx.lineWidth = innermost ? 1 + tint * 0.6 : 1;
    ctx.stroke();
  }

  if (presence === "listening" && !reduced) {
    const radius = base * 1.72;
    for (let s = 0; s < 3; s++) {
      const a0 = t * 0.11 + s * 2.094;
      const span = 0.5 + micLevel * 0.5;
      ctx.beginPath();
      ctx.arc(cx, cy, radius + s * 9, a0, a0 + span);
      ctx.strokeStyle = `rgba(${ink},${(0.1 + micLevel * 0.18).toFixed(3)})`;
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }
  if (presence === "listening" && reduced) {
    ctx.beginPath();
    ctx.arc(cx, cy, base * 1.72, 0, Math.PI * 2);
    ctx.strokeStyle = `rgba(${ink},0.2)`;
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
}
