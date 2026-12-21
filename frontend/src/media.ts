/**
 * Real microphone and camera, and a real level off them.
 *
 * The pre-flight screen exists to be believed, so nothing here is simulated: if
 * the bars move, the browser is genuinely receiving audio from the device the
 * candidate is about to be interviewed on.
 */

import { reportIssue } from "./issues";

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

/** Audio could not be opened for a reason other than the candidate refusing. */
export class MicrophoneUnavailable extends Error {}

function errorName(error: unknown): string {
  return error instanceof Error || (typeof DOMException !== "undefined" && error instanceof DOMException)
    ? (error as Error).name
    : "";
}

const AUDIO_CONSTRAINTS = { echoCancellation: true, noiseSuppression: true };

/**
 * Ask for both devices at once.
 *
 * One prompt rather than two: a candidate who is asked twice tends to read the
 * second as something having gone wrong. Only a genuine refusal
 * (NotAllowedError / SecurityError) is a decline. A missing or busy camera
 * falls back to audio-only, since the interview is voice-first; if audio
 * itself cannot be opened that is a device problem, never a decline.
 */
export async function requestDevices(): Promise<DeviceCheck> {
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: AUDIO_CONSTRAINTS,
      video: { width: { ideal: 640 }, height: { ideal: 480 } },
    });
  } catch (error) {
    const name = errorName(error);
    if (name === "NotAllowedError" || name === "SecurityError") {
      throw new PermissionDenied(error instanceof Error ? error.message : "device access refused");
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: AUDIO_CONSTRAINTS });
    } catch (audioError) {
      const audioName = errorName(audioError);
      if (audioName === "NotAllowedError" || audioName === "SecurityError") {
        throw new PermissionDenied(
          audioError instanceof Error ? audioError.message : "device access refused",
        );
      }
      reportIssue("media_unavailable", audioError);
      throw new MicrophoneUnavailable(
        "We can't reach your microphone — check it isn't in use by another app, then reload.",
      );
    }
  }

  return {
    stream,
    microphoneLabel: stream.getAudioTracks()[0]?.label || "Microphone",
    cameraLabel: stream.getVideoTracks()[0]?.label || "No camera",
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