"""Downloads ONLY the audio segment needed to transcribe an extract, when neither the source's audio
nor its proxy is on disk anymore (docs/storage.md). A few MB, never the video."""
import os

from .. import task_queue
from ..config import PI_CIRCUIT_BREAKER_OPEN_SECONDS, YTDLP_PROXY_PLATFORMS
from . import ffmpeg, yt_dlp
from .clipper_errors import ClipperError, map_download_error
from .pi_circuit_breaker import record_pi_download_outcome

# Margin after the requested end (yt-dlp already adds 2 s): a word cut at the end would be
# transcribed wrong.
SEGMENT_END_MARGIN_SECONDS = 1.0


async def download_audio_segment(
  process_key: str, url: str, platform: str, start: float, end: float, out_dir: str,
  audio_language: str | None = None, lease: "task_queue.TaskLease | None" = None,
) -> str:
  """Path of a mono mp3 covering [start, end] (seconds of the SOURCE video). Transcript timestamps are
  relative to `start`."""
  apply_proxy = platform in YTDLP_PROXY_PLATFORMS
  if apply_proxy and lease is not None and not await task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Proxy résidentiel temporairement indisponible (disjoncteur ouvert).", PI_CIRCUIT_BREAKER_OPEN_SECONDS,
    )
  os.makedirs(out_dir, exist_ok=True)
  try:
    path, _sections = await yt_dlp.download(
      process_key, url, out_dir, start_time=f"{start:.3f}", duration=int(end - start + SEGMENT_END_MARGIN_SECONDS),
      apply_proxy=apply_proxy, allow_full_fallback=False, audio_language=audio_language, audio_only=True, label="audio-segment",
    )
  except yt_dlp.RangeDownloadError:
    raise ClipperError(
      "RANGE_UNSUPPORTED_PLATFORM",
      "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
    )
  except RuntimeError as e:
    await record_pi_download_outcome(apply_proxy, ok=False, error_message=str(e))
    raise map_download_error(str(e))
  await record_pi_download_outcome(apply_proxy, ok=True)
  await ffmpeg.ensure_valid_media(path)
  return path
