"""Téléchargement du SEUL segment audio nécessaire à la transcription d'un
extrait, quand ni l'audio ni le proxy de la source ne sont plus sur disque
(fichiers expirés, voir orphee/docs/storage.md). Quelques Mo, jamais la vidéo."""
import os

from .. import task_queue
from ..config import PI_CIRCUIT_BREAKER_OPEN_SECONDS, YTDLP_PROXY_PLATFORMS
from . import ffmpeg, yt_dlp
from .clipper_errors import ClipperError, map_download_error
from .pi_circuit_breaker import record_pi_download_outcome

# Marge après la fin demandée (yt-dlp ajoute déjà 2 s) : un mot coupé en fin
# de plage serait transcrit de travers.
SEGMENT_END_MARGIN_SECONDS = 1.0


async def download_audio_segment(
  process_key: str, url: str, platform: str, start: float, end: float, out_dir: str,
  audio_language: str | None = None, lease: "task_queue.TaskLease | None" = None,
) -> str:
  """Chemin d'un mp3 mono couvrant [start, end] (secondes de la VIDÉO source).
  Les timestamps de la transcription sont relatifs à `start`."""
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
