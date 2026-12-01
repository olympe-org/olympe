"""Restores the files of an expired source (720p proxy and audio).

Video files are caches, deleted 48 h after the last access (storage/retention). When the user comes
back they are downloaded again through the queue, visible in the tracking, WITHOUT calling Gemini
or Whisper and without touching the analysis status: the data never left the database."""
import os

from .. import clipper_store, task_queue
from ..config import PI_CIRCUIT_BREAKER_OPEN_SECONDS, YTDLP_PROXY_PLATFORMS
from ..storage import fsops, paths, retention
from . import clipper_pipeline, ffmpeg
from .clipper_errors import ClipperError


async def restore_source_files(source_id: str, lease: "task_queue.TaskLease | None" = None) -> None:
  source = await clipper_store.db_get_source(source_id)
  if source is None:
    raise ClipperError("INTERNAL", "Source introuvable.")
  proxy, audio = paths.proxy_path(source_id), paths.audio_path(source_id)
  if source.get("purged_at") is None and os.path.isfile(proxy):
    await retention.mark_source_files_restored(source_id, proxy, audio if os.path.isfile(audio) else None)
    return  # already there (restored twice, or analysis relaunched meanwhile)

  platform = source["platform"]
  if platform in YTDLP_PROXY_PLATFORMS and lease is not None and not await task_queue.circuit_breaker_may_proceed(
    task_queue.RESOURCE_PI_DOWNLOAD, lease,
  ):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Téléchargement via le proxy résidentiel temporairement indisponible (disjoncteur ouvert).",
      retry_delay_seconds=PI_CIRCUIT_BREAKER_OPEN_SECONDS,
    )

  work_dir = paths.tmp_dir(lease.task_id if lease is not None else f"restore-{source_id}")
  try:
    fsops.ensure_dir(paths.source_dir(source_id))
    await clipper_pipeline.download_proxy_720p(
      source_id, source.get("source_webpage_url") or source["url"], platform,
      float(source["requested_start_seconds"]), float(source["requested_end_seconds"]),
      source.get("audio_language_used"), work_dir, proxy,
    )
    await ffmpeg.ensure_valid_media(proxy)
    await ffmpeg.extract_audio_mono(source_id, proxy, audio)
  finally:
    fsops.delete_quietly(work_dir, "restauration terminée : dossier temporaire")
  await retention.mark_source_files_restored(source_id, proxy, audio)
