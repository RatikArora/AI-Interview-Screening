"""Recording the interview.

The candidate's camera and the interview audio, composited into one file. Not
the screen: a screen capture picks up notifications, other tabs and personal
messages, which is a far larger intrusion than a face, and it is trivially
defeated by sharing a single tab. What the recording is *for* is a recruiter
listening back to the moment a finding cites, and a candidate contesting how
their interview was conducted — both of which the camera and audio serve.

Nothing in the report is derived from the video. The face is not scored, not
analysed, and not used as evidence of anything.

Egress runs inside LiveKit and uploads straight to object storage, so the media
never passes through this application and no worker holds a growing file in
memory for half an hour.

Failure here never stops an interview. An interview conducted without a
recording is a lesser interview; an interview refused because the recorder was
unavailable is no interview at all.
"""

from __future__ import annotations

from livekit import api

from screening.core.config import settings
from screening.core.logging import get_logger

logger = get_logger(__name__)


def storage_key_for(interview_id: str, offset_seconds: int = 0) -> str:
    """Path within the bucket, one per recording segment.

    Named by the offset into the interview so a rejoined session writes a second
    object instead of overwriting the first, and so listing the prefix returns
    the segments in order. Playback stitches them; see services/storage.py.
    """
    return f"interviews/{interview_id}/interview-{offset_seconds:06d}.mp4"


def _s3_upload() -> api.S3Upload:
    """S3-compatible upload config: MinIO locally, Supabase Storage in production.

    ``force_path_style`` because MinIO serves buckets as a path rather than a
    subdomain; Supabase and R2 both accept it too, so one setting covers all.
    """
    return api.S3Upload(
        access_key=settings.storage_access_key.get_secret_value(),
        secret=settings.storage_secret_key.get_secret_value(),
        bucket=settings.storage_bucket,
        region=settings.storage_region,
        endpoint=settings.storage_endpoint_url,
        force_path_style=True,
    )


def _encoding() -> api.EncodingOptions:
    """Deliberately modest video, deliberately untouched audio.

    LiveKit's lowest preset is 720p30, which is far more than this recording is
    for. Nothing in the report is derived from the video — it exists so a
    recruiter can watch back the moment a finding cites, and so a candidate can
    contest how their interview was conducted. 480p at 15fps serves both; a
    talking head does not need 30 frames a second.

    The audio is the part that matters and is not economised on. It carries the
    interview itself, it is what somebody listens to when a quote looks wrong,
    and 96 kbit/s AAC at 44.1 kHz is transparent for speech while costing a
    fraction of the video. The framerate is where the saving comes from, not the
    sound.
    """
    return api.EncodingOptions(
        width=settings.recording_width,
        height=settings.recording_height,
        framerate=settings.recording_framerate,
        video_codec=api.VideoCodec.H264_MAIN,
        video_bitrate=settings.recording_video_bitrate_kbps,
        audio_codec=api.AudioCodec.AAC,
        audio_bitrate=settings.recording_audio_bitrate_kbps,
        audio_frequency=44_100,
    )


async def start_recording(
    interview_id: str, room: str, *, offset_seconds: int = 0
) -> tuple[str, str] | None:
    """Begin recording. Returns ``(egress_id, storage_key)``, or None on failure.

    A speaker layout rather than a grid: the interviewer publishes no video, so
    a grid would spend half the frame on an empty tile.
    """
    key = storage_key_for(interview_id, offset_seconds)
    client = api.LiveKitAPI(
        url=settings.livekit_url,
        api_key=settings.livekit_api_key.get_secret_value(),
        api_secret=settings.livekit_api_secret.get_secret_value(),
    )
    try:
        info = await client.egress.start_room_composite_egress(
            api.RoomCompositeEgressRequest(
                room_name=room,
                layout="speaker",
                audio_only=settings.recording_audio_only,
                advanced=_encoding(),
                file_outputs=[
                    api.EncodedFileOutput(
                        file_type=api.EncodedFileType.MP4,
                        filepath=key,
                        s3=_s3_upload(),
                    )
                ],
            )
        )
    except Exception as exc:
        # Error, not warning: the interview carries on, but the recruiter will
        # get no video, and that should be impossible to miss in the logs.
        logger.error(
            "recording_start_failed",
            interview_id=interview_id,
            error=str(exc),
            hint="LiveKit egress is not running, or the storage bucket is unreachable",
        )
        from screening.services.issues import record_issue

        await record_issue(
            "recording_start_failed",
            f"{exc} (egress not running, or storage unreachable)",
            source="agent",
            interview_id=interview_id,
        )
        return None
    finally:
        await client.aclose()

    logger.info("recording_started", interview_id=interview_id, egress_id=info.egress_id, key=key)
    return info.egress_id, key


async def stop_recording(interview_id: str, egress_id: str) -> None:
    """Stop an egress. LiveKit also stops it when the room empties.

    Called explicitly anyway so the file is finalised at the moment the
    interview ends rather than whenever the room happens to time out.
    """
    client = api.LiveKitAPI(
        url=settings.livekit_url,
        api_key=settings.livekit_api_key.get_secret_value(),
        api_secret=settings.livekit_api_secret.get_secret_value(),
    )
    try:
        await client.egress.stop_egress(api.StopEgressRequest(egress_id=egress_id))
        logger.info("recording_stopped", interview_id=interview_id, egress_id=egress_id)
    except Exception as exc:
        logger.warning("recording_stop_failed", interview_id=interview_id, error=str(exc))
    finally:
        await client.aclose()


__all__ = ["start_recording", "stop_recording", "storage_key_for"]
