"""Execution of a plain download in the worker: limits, passage cutting, thumbnail and failures."""
import asyncio
import os
import shutil
import time
from typing import Optional
import psutil
from .. import config, downloads
from . import ffmpeg
from ..storage import fsops, paths, quota
from ..job_store import (
  DONE, FAILED, PROCESSING, cleanup_job_artifacts, db_set_job_picture, db_set_local_thumbnail, set_fraction,
  db_get_job, db_increment_metrics, db_increment_user_metrics, db_update_job_status, get_processes,
  unregister_process, update_job,
)
from . import yt_dlp
from .platform import detect_platform
from .clipper_errors import ClipperError, map_download_error
from .email import send_video_failed, send_video_ready


class DownloadRefused(RuntimeError):
  """A failure whose message is meant for the person, and that trying again would not change."""


class PassageError(DownloadRefused):
  """The asked passage cannot be produced."""


class TechnicalError(str):
  """The technical text of a failed download (logs, proxy breaker, task). `permanent`: the worker
  must not try the same download again."""
  permanent = False


_PASSAGE_FAILED = "Le passage demandé n'a pas pu être découpé. Réessaie plus tard, ou télécharge la vidéo entière."
_PASSAGE_PAST_END = "Le début du passage demandé dépasse la fin de la vidéo."
_DOWNLOAD_FAILED = "Le téléchargement a échoué. Réessaie, ou contacte le support si ça persiste."


def _user_error(error: Exception) -> str:
  """What the person reads (tracking, library, mail) for a failed download; never the technical text."""
  if isinstance(error, DownloadRefused):
    return str(error)
  if isinstance(error, RuntimeError):
    known = map_download_error(str(error))
    if known.code != "INTERNAL":
      return known.message
    return _PASSAGE_FAILED if isinstance(error, yt_dlp.RangeDownloadError) else _DOWNLOAD_FAILED
  if isinstance(error, ClipperError) and error.code != "SOURCE_FILE_CORRUPT":   # that one names a path
    return error.message
  return _DOWNLOAD_FAILED


def full_limit_label() -> str:
  limit = config.DOWNLOAD_MAX_FULL_SECONDS
  return f"{limit // 3600} h" if limit % 3600 == 0 else f"{limit // 60} min"


_LIMIT_CHECK_SECONDS = 0.5


def _folder_bytes(folder: str) -> int:
  total = 0
  for root, _, files in os.walk(folder):
    for name in files:
      try:
        total += os.path.getsize(os.path.join(root, name))
      except OSError:                 # a fragment removed while we look
        pass
  return total


def _kill_download(job_id: str) -> None:
  """yt-dlp AND what it started (ffmpeg): killing the parent alone would leave the child writing."""
  for process in get_processes(job_id):
    try:
      parent = psutil.Process(process.pid)
      for child in parent.children(recursive=True):
        child.kill()
      parent.kill()
    except (psutil.NoSuchProcess, ProcessLookupError):
      pass
  unregister_process(job_id)


async def _within_limits(job_id: str, folder: str, work):
  """Runs a download whose length nobody knows in advance, and stops it past the size or time limit."""
  max_bytes = config.DOWNLOAD_UNKNOWN_MAX_MB * 1024 * 1024
  deadline = time.monotonic() + config.DOWNLOAD_UNKNOWN_TIMEOUT_SECONDS
  task = asyncio.ensure_future(work)
  try:
    while True:
      done, _ = await asyncio.wait({task}, timeout=_LIMIT_CHECK_SECONDS)
      if _folder_bytes(folder) > max_bytes:
        raise DownloadRefused(f"Cette vidéo est trop lourde pour être téléchargée en entier "
                              f"(plus de {config.DOWNLOAD_UNKNOWN_MAX_MB} Mo).")
      if done:
        return task.result()
      if time.monotonic() > deadline:
        raise DownloadRefused("Le téléchargement a pris trop de temps : il a été arrêté.")
  finally:
    if not task.done():
      _kill_download(job_id)
      task.cancel()
      await asyncio.gather(task, return_exceptions=True)


async def _measured_duration(path: str) -> int:
  """The duration read on the file, refused when it cannot be read or is over the limit."""
  length = await ffmpeg.probe_duration(path)
  if length is None or length <= 0:
    raise DownloadRefused("La durée de cette vidéo n'a pas pu être vérifiée : elle n'a pas été gardée.")
  if length > config.DOWNLOAD_MAX_FULL_SECONDS + 1:
    raise DownloadRefused(f"Cette vidéo dépasse {full_limit_label()} : elle ne peut pas être téléchargée en entier.")
  return max(1, round(length))


# What the source itself says: trying again would not change it.
_NEVER_RETRIED_CODES = {"SOURCE_PRIVATE", "SOURCE_UNAVAILABLE", "SOURCE_UNSUPPORTED"}


def _is_permanent(error: Exception) -> bool:
  if isinstance(error, DownloadRefused):
    return True
  return isinstance(error, RuntimeError) and map_download_error(str(error)).code in _NEVER_RETRIED_CODES


async def _handle_pipeline_failure(job_id: str, user_id: str, e: Exception, clip_count: int, template: str,
                                   will_retry: bool = False) -> None:
  """Handles a failed or cancelled background job: status, e-mail and disk cleanup."""
  job_dir = paths.job_dir(user_id, job_id)

  print(f"[pipeline] job={job_id} FAILED: {e}")     # the technical text: logs only
  if will_retry:
    # The job stays under way and nobody is told yet. The next attempt starts from nothing.
    fsops.delete_quietly(job_dir, "téléchargement à réessayer")
    return
  message = _user_error(e)
  update_job(job_id, status=FAILED, message=message)
  await db_update_job_status(job_id, FAILED, error=message)
  job = await db_get_job(job_id)
  await send_video_failed(
    user_id, job_id, job["title"] if job else job_id, message,
    clip_count=clip_count, template=template,
  )
  fsops.delete_quietly(job_dir, "job échoué")


async def run_download_pipeline(
  job_id: str,
  user_id: str,
  url: str,
  start_time: Optional[str],
  duration: Optional[int],
  source_duration: Optional[int],
  quality: str = downloads.DEFAULT_QUALITY,
  retry_possible: bool = False,
) -> Optional[str]:
  """Plain download of the source video, whole or one passage.
  Returns the technical error of a failure (for the worker's circuit breaker), else None."""
  try:
    raw_dir = fsops.ensure_dir(paths.job_subdir(user_id, job_id, "raw"))

    audio = quality == downloads.QUALITY_AUDIO
    progress = downloads.YtDlpProgress()    # never goes back within an attempt; each attempt starts anew
    set_fraction(job_id, None)

    def on_line(line: str) -> None:
      value = progress.feed(line)
      if value is not None:
        set_fraction(job_id, value)
        update_job(job_id)

    options = ({"audio_only": True, "audio_quality": "0"} if audio
               else {"best_height": downloads.target_height(quality), "faststart": True})
    passage = start_time is not None and duration is not None
    # Known before downloading anything: refused at once, never tried again.
    if passage and source_duration and yt_dlp.parse_seconds(start_time) >= source_duration:
      raise PassageError(_PASSAGE_PAST_END)
    # A failed range cut may fall back to the WHOLE video, cut here afterwards — only for a source
    # known to be short enough to be downloaded whole (same rule as a download without a passage).
    short = source_duration is not None and source_duration <= config.DOWNLOAD_MAX_FULL_SECONDS
    unbounded = not passage and not source_duration      # nothing says how long it is
    work = yt_dlp.download(
      job_id, url, raw_dir, start_time=start_time, duration=duration, on_line=on_line,
      allow_full_fallback=not passage or short, **options,
    )
    source_file, sections_used = await (_within_limits(job_id, raw_dir, work) if unbounded else work)
    if unbounded:
      source_duration = await _measured_duration(source_file)
    if passage:
      source_file, duration = await _cut_to_passage(job_id, source_file, raw_dir, start_time, duration, audio, sections_used)

    path = paths.job_output_path(user_id, job_id, audio)
    shutil.move(source_file, path)
    width, height = (None, None) if audio else await ffmpeg.probe_dimensions(path)
    obtained = downloads.QUALITY_AUDIO if audio else downloads.obtained_quality(width, height)
    await db_set_job_picture(job_id, obtained, width, height)
    if not audio and detect_platform(url) == "tiktok":
      codec, _ = await ffmpeg.probe_video_stream(path)
      if codec != "h264":
        print(f"[download] TikTok sans H.264 job={job_id} : fichier livré en {codec or 'codec inconnu'}")
    if not audio:
      await _take_thumbnail(job_id, user_id, path, duration if duration is not None else source_duration)

    file_size = os.path.getsize(path) if os.path.exists(path) else None
    clip_duration = duration if duration is not None else source_duration

    update_job(job_id, status=DONE, message="Vidéo prête !")
    await db_update_job_status(job_id, DONE, file_size_bytes=file_size, duration_seconds=clip_duration)
    await db_increment_metrics(duration_seconds=clip_duration or 0, clips_used=1)
    await db_increment_user_metrics(user_id, duration_seconds=clip_duration or 0, clips_used=1)
    cleanup_job_artifacts(user_id, job_id)
    await quota.evict_after_batch(user_id, [job_id])   # over quota: the oldest videos (never this one) lose their file
    job = await db_get_job(job_id)
    await send_video_ready(
      user_id, job_id, job["title"] if job else job_id, clip_duration or 0, file_size=file_size, audio=audio,
    )
  except asyncio.CancelledError:
    pass
  except Exception as e:
    job = await db_get_job(job_id)
    if job and job["status"] == DONE:     # what failed came AFTER the success: the video stays
      print(f"[pipeline] job={job_id} terminé, mais la suite a échoué : {e}")
      return None
    permanent = _is_permanent(e)
    await _handle_pipeline_failure(job_id, user_id, e, clip_count=1, template="download",
                                   will_retry=retry_possible and not permanent)
    technical = TechnicalError(e)
    technical.permanent = permanent
    return technical
  finally:
    set_fraction(job_id, None)
  return None


async def _cut_to_passage(job_id: str, source: str, work_dir: str, start_time: str, duration: int,
                          audio: bool, sections_used: bool) -> tuple[str, int]:
  """The file of exactly the asked passage, and its length in seconds. NEVER a longer file.

  `sections_used`: the file already starts at the passage but runs 2 s too long (yt_dlp.download's
  margin). Otherwise it is the WHOLE video (fallback), cut here at both ends."""
  start = 0.0 if sections_used else yt_dlp.parse_seconds(start_time)
  total = await ffmpeg.probe_duration(source)
  if total is not None and start >= total:
    raise PassageError(_PASSAGE_PAST_END)
  output = os.path.join(work_dir, "passage" + (".mp3" if audio else ".mp4"))
  update_job(job_id, status=PROCESSING, message="Découpe du passage...")
  try:
    await ffmpeg.cut_passage(job_id, source, start, duration, output, audio_only=audio, reencode=not sections_used)
  except (RuntimeError, ClipperError) as e:
    print(f"[download] découpe impossible job={job_id} : {e}")
    raise PassageError(_PASSAGE_FAILED) from e
  length = await ffmpeg.probe_duration(output)
  if length is None or length > duration + 1.0:
    print(f"[download] découpe refusée job={job_id} : {length} s obtenues pour {duration} s demandées")
    raise PassageError(_PASSAGE_FAILED)
  os.remove(source)
  return output, min(duration, max(1, round(length)))     # shorter when the video ends first


async def _take_thumbnail(job_id: str, user_id: str, video: str, duration: Optional[int]) -> None:
  """The download's own picture, from its file (the platform's address can expire). Never fatal."""
  try:
    await ffmpeg.extract_frame(job_id, video, max(0.0, (duration or 0) * 0.1), paths.job_thumbnail_path(user_id, job_id))
    await db_set_local_thumbnail(job_id)
  except Exception as e:  # noqa: BLE001 - a picture never fails a download
    print(f"[download] miniature impossible job={job_id} : {e}")
