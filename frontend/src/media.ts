/**
 * Real microphone and camera, and a real level off them.
 *
 * The pre-flight screen exists to be believed, so nothing here is simulated: if
 * the bars move, the browser is genuinely receiving audio from the device the
 * candidate is about to be interviewed on.
 */

export interface LevelMeter {
  /** Current loudness, 0..1, smoothed only by the caller. */
  level(): number;
  close(): void;
}

/** RMS over the time-domain buffer — loudness, not spectrum. */
export function createLevelMeter(stream: MediaStream): LevelMeter {
  const context = new AudioContext();
  // Browsers hand back a suspended context whenever they are not certain a
  // gesture preceded it, and a suspended analyser reads silence forever — the
  // pre-flight bars would sit flat and tell the candidate their working
  // microphone is dead.
  void context.resume();
  const analyser = context.createAnalyser();
  analyser.fftSize = 1024;
  // Short window: this drives an animation, and a long one lags visibly behind
  // the voice it is supposed to be showing.
  analyser.smoothingTimeConstant = 0.4;
  context.createMediaStreamSource(stream).connect(analyser);
  const buffer = new Float32Array(analyser.fftSize);

  return {
    level() {
      analyser.getFloatTimeDomainData(buffer);
      let sum = 0;
      for (const sample of buffer) sum += sample * sample;
      const rms = Math.sqrt(sum / buffer.length);
      // Speech RMS sits well under 0.2; scaling here rather than in the
      // animation keeps "how loud is loud" in one place.
      return Math.min(1, rms * 5);
    },
    close() {
      // Closing twice throws, and React's development remount makes that a
      // normal thing to happen rather than a bug in the caller.
      if (context.state !== "closed") void context.close();
    },
  };
}

export interface DeviceCheck {
  stream: MediaStream;
  microphoneLabel: string;
  cameraLabel: string;
}

export class PermissionDenied extends Error {}

/**
 * Ask for both devices at once.
 *
 * One prompt rather than two: a candidate who is asked twice tends to read the
 * second as something having gone wrong. A refusal here is not an error state
 * in the product sense — it routes to the declined screen, same as saying no
 * to the consent notice, because it means the same thing.
 */
export async function requestDevices(): Promise<DeviceCheck> {
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
      video: { width: { ideal: 640 }, height: { ideal: 480 } },
    });
  } catch (error) {
    throw new PermissionDenied(error instanceof Error ? error.message : "device access refused");
  }

  return {
    stream,
    microphoneLabel: stream.getAudioTracks()[0]?.label || "Microphone",
    cameraLabel: stream.getVideoTracks()[0]?.label || "Camera",
  };
}

export function stopStream(stream: MediaStream | null): void {
  stream?.getTracks().forEach((track) => track.stop());
}

/** Round-trip to our own origin. Not a WebRTC RTT, and labelled as such. */
export async function measureRoundTrip(): Promise<number | null> {
  const started = performance.now();
  try {
    await fetch("/api/v1/interview/consent", { cache: "no-store" });
  } catch {
    return null;
  }
  return Math.round(performance.now() - started);
}

export function browserName(): string {
  const agent = navigator.userAgent;
  const match =
    /(Chrome|Chromium)\/(\d+)/.exec(agent) ??
    /(Firefox)\/(\d+)/.exec(agent) ??
    /Version\/(\d+).*(Safari)/.exec(agent);
  if (!match) return "Unknown browser";
  return /Safari/.test(match[0]) && !/Chrome/.test(agent)
    ? `Safari ${match[1]}`
    : `${match[1]} ${match[2]}`;
}

/**
 * Whether this browser can run the interview at all.
 *
 * Checked before the candidate spends five minutes on a device check that was
 * never going to end in a working call.
 */
export function isSupported(): boolean {
  return (
    typeof navigator.mediaDevices?.getUserMedia === "function" &&
    typeof RTCPeerConnection === "function" &&
    typeof AudioContext === "function"
  );
}
