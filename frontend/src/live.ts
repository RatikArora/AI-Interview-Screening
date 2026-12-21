/**
 * The live interview session: LiveKit in, screen state out.
 *
 * Everything the candidate's screen knows about the interview arrives over the
 * data channel, one message at a time. The browser is never given the
 * blueprint — it cannot show question four early because it has not been told
 * question four exists.
 */

import { reportIssue } from "./issues";
import {
  ConnectionQuality,
  ConnectionState,
  RemoteAudioTrack,
  Room,
  RoomEvent,
  Track,
} from "livekit-client";
import { useCallback, useEffect, useRef, useState } from "react";

import { createLevelMeter, type LevelMeter } from "./media";
import type { Presence } from "./orb";

const TOPIC = "interview";

export interface Snippet {
  language: string;
  repository: string;
  path: string;
  url: string;
  start_line: number;
  content: string;
}

export interface SectionState {
  section: number;
  section_title: string;
  total_sections: number;
  remaining_seconds: number;
}



export type Phase = "connecting" | "live" | "reconnecting" | "ended";

export interface SessionState {
  phase: Phase;
  section: SectionState | null;
  /** A question the interviewer deliberately put up, via `show_on_screen`.
   *  Short, chosen, and set in display type. Persists until it puts up
   *  another — clearing it per topic blanked the screen for the second before
   *  the next one arrived. */
  displayed: string | null;
  /** The interviewer's last spoken sentence, shown small. It is speech, not a
   *  chosen line: the opening greeting alone runs to a paragraph. Rendering it
   *  as a headline turned the candidate's screen into a wall of text with its
   *  top clipped off. */
  spoken: string | null;
  /** Which of the two above is the one to actually render right now — whichever
   *  arrived most recently. `show_on_screen` is a tool call the interviewer
   *  sometimes skips on a follow-up; without this, `displayed` (once ever set)
   *  permanently outranked every later `spoken` update and the screen froze on
   *  the first question while the interviewer kept talking past it. */
  latest: "displayed" | "spoken" | null;
  code: Snippet | null;
  presence: Presence;
  connectionPoor: boolean;
  /** Questions the interviewer has finished asking — the answer count on the
   *  reconnecting screen, counted here because the backend never sends it. */
  answered: number;
  error: string | null;
}

interface Incoming {
  type: string;
  [key: string]: unknown;
}

export interface Session extends SessionState {
  leave: () => void;
  /** Live levels for the orb. Read every frame, so not React state. */
  levels: { env: number; mic: number };
  localVideo: MediaStream | null;
}

export function useInterviewSession(
  connection: { url: string; token: string } | null,
  options: { camera: boolean },
): Session {
  const [state, setState] = useState<SessionState>({
    phase: "connecting",
    section: null,
    displayed: null,
    spoken: null,
    latest: null,
    code: null,
    presence: "idle",
    connectionPoor: false,
    answered: 0,
    error: null,
  });
  const [localVideo, setLocalVideo] = useState<MediaStream | null>(null);

  const roomRef = useRef<Room | null>(null);
  const levels = useRef({ env: 0, mic: 0 });
  const meters = useRef<{ env: LevelMeter | null; mic: LevelMeter | null }>({
    env: null,
    mic: null,
  });
  // Read by the RAF loop in the orb, so it must not be React state: a setState
  // per audio frame would re-render the whole interview sixty times a second.
  const sampler = useRef<number>(0);

  const cameraWanted = options.camera;

  useEffect(() => {
    if (!connection) return;

    const room = new Room({ adaptiveStream: true, dynacast: true });
    roomRef.current = room;
    let disposed = false;

    const decoder = new TextDecoder();

    // If the interviewer never joins, the candidate would wait in silence
    // forever. Started on connect; cleared by the first sign of the interviewer.
    let joinTimer: number | undefined;
    const clearJoinTimer = () => {
      if (joinTimer !== undefined) {
        window.clearTimeout(joinTimer);
        joinTimer = undefined;
      }
    };

    room
      .on(RoomEvent.DataReceived, (payload: Uint8Array, _participant, _kind, topic?: string) => {
        if (topic !== TOPIC) return;
        let message: Incoming;
        try {
          message = JSON.parse(decoder.decode(payload)) as Incoming;
        } catch {
          return;
        }
        clearJoinTimer();
        setState((previous) => reduce(previous, message));
      })
      .on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind !== Track.Kind.Audio) return;
        clearJoinTimer();
        // Attaching is what plays it. Without this the interviewer is silent.
        const element = track.attach();
        element.autoplay = true;
        document.body.appendChild(element);
        if (track instanceof RemoteAudioTrack) {
          meters.current.env?.close();
          meters.current.env = createLevelMeter(new MediaStream([track.mediaStreamTrack]));
        }
      })
      .on(RoomEvent.TrackUnsubscribed, (track) => {
        track.detach().forEach((element) => element.remove());
        if (track.kind === Track.Kind.Audio) {
          meters.current.env?.close();
          meters.current.env = null;
        }
      })
      .on(RoomEvent.Reconnecting, () => setState((p) => ({ ...p, phase: "reconnecting" })))
      .on(RoomEvent.Reconnected, () => setState((p) => ({ ...p, phase: "live" })))
      .on(RoomEvent.Disconnected, () => {
        clearJoinTimer();
        setState((p) => ({ ...p, phase: "ended" }));
      })
      .on(RoomEvent.ConnectionQualityChanged, (quality, participant) => {
        if (participant?.identity !== room.localParticipant.identity) return;
        setState((p) => ({ ...p, connectionPoor: quality === ConnectionQuality.Poor }));
      });

    void (async () => {
      try {
        await room.connect(connection.url, connection.token);
        if (disposed) return;
        joinTimer = window.setTimeout(() => {
          joinTimer = undefined;
          if (disposed) return;
          reportIssue("interviewer_join_timeout", "interviewer did not join within 45s");
          setState((p) => ({
            ...p,
            phase: "ended",
            error: "The interviewer couldn't join. Please reload the page to try again.",
          }));
        }, 45_000);

        // Permission was granted on the pre-flight screen, so these do not
        // prompt again — they publish the same devices the candidate checked.
        await room.localParticipant.setMicrophoneEnabled(true);
        if (cameraWanted) await room.localParticipant.setCameraEnabled(true);

        const mic = room.localParticipant.getTrackPublication(Track.Source.Microphone)?.track;
        if (mic) {
          meters.current.mic = createLevelMeter(new MediaStream([mic.mediaStreamTrack]));
        }
        const camera = room.localParticipant.getTrackPublication(Track.Source.Camera)?.track;
        if (camera) setLocalVideo(new MediaStream([camera.mediaStreamTrack]));

        setState((p) => ({ ...p, phase: "live" }));
      } catch (error) {
        if (disposed) return;
        reportIssue("media_unavailable", error);
        setState((p) => ({
          ...p,
          phase: "ended",
          error: error instanceof Error ? error.message : "could not connect",
        }));
      }
    })();

    sampler.current = window.setInterval(() => {
      levels.current.env = meters.current.env?.level() ?? 0;
      levels.current.mic = meters.current.mic?.level() ?? 0;
    }, 40);

    return () => {
      disposed = true;
      clearJoinTimer();
      window.clearInterval(sampler.current);
      meters.current.env?.close();
      meters.current.mic?.close();
      meters.current = { env: null, mic: null };
      void room.disconnect();
      roomRef.current = null;
    };
  }, [connection, cameraWanted]);

  // Whether the interview tab still has the candidate's attention. Disclosed on
  // the consent screen, recorded with a timestamp, and never shown to the
  // interviewer — a recruiter reads it next to the transcript and decides what
  // it meant. Both events are listened for because they catch different things:
  // `visibilitychange` sees another tab, `blur` sees another application.
  useEffect(() => {
    if (!connection) return;

    const send = (type: "focus_lost" | "focus_returned") => {
      const room = roomRef.current;
      if (!room || room.state !== ConnectionState.Connected) return;
      void room.localParticipant.publishData(
        new TextEncoder().encode(JSON.stringify({ type })),
        { reliable: true, topic: TOPIC },
      );
    };
    // Switching tabs fires both listeners; the backend counts a run of losses
    // once, so the duplicate is harmless and the coverage is worth it.
    const onVisibility = () =>
      send(document.visibilityState === "hidden" ? "focus_lost" : "focus_returned");
    const onBlur = () => send("focus_lost");
    const onFocus = () => send("focus_returned");

    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("blur", onBlur);
    window.addEventListener("focus", onFocus);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("focus", onFocus);
    };
  }, [connection]);

  const leave = useCallback(() => {
    void roomRef.current?.disconnect();
    setState((p) => ({ ...p, phase: "ended" }));
  }, []);

  return { ...state, leave, levels: levels.current, localVideo };
}

function reduce(state: SessionState, message: Incoming): SessionState {
  switch (message.type) {
    case "section":
      return {
        ...state,
        section: message as unknown as SectionState,
        // The previous question deliberately stays up until the interviewer
        // puts the next one there. Clearing here blanked the screen for the
        // second between the topic changing and the new wording arriving, which
        // read as the interview skipping a question that was still being asked.
        // Code does clear: it belongs to one question, and stale code is worse
        // than none.
        code: null,
        answered: state.section ? state.answered + 1 : state.answered,
      };
    case "display": {
      const text = String(message.text ?? "") || state.displayed;
      return { ...state, displayed: text, latest: text ? "displayed" : state.latest };
    }
    case "spoken": {
      const text = String(message.text ?? "") || state.spoken;
      return { ...state, spoken: text, latest: text ? "spoken" : state.latest };
    }
    case "code":
      return { ...state, code: message as unknown as Snippet };
    case "presence":
      return { ...state, presence: (message.state as Presence) ?? "idle" };
    case "status":
      return message.phase === "ended" ? { ...state, phase: "ended" } : state;
    default:
      return state;
  }
}
