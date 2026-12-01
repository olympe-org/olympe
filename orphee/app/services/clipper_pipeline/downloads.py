"""Getting the source video: per-variant downloads, retries and the proxy circuit breaker."""
import asyncio
import os
import shutil
from ... import clipper_store, task_queue
import re
from ...config import (
  CLIPPER_MAX_ANALYSIS_SECONDS, CLIPPER_PROXY_FFMPEG_THREADS, PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS,
  PI_CIRCUIT_BREAKER_OPEN_SECONDS, YTDLP_PROXY_PLATFORMS,
)
from .. import ffmpeg, yt_dlp
from ..clipper_errors import ClipperError, map_download_error
from ..download_strategy import (
  estimate_format_bitrate_bps, measure_throughput_bps, pick_probe_url, should_download_whole,
)
from ..email import send_pi_circuit_breaker_alert
from .common import _fmt_hhmmss


# Failures of the residential proxy itself. Any other download error (broken video, unsupported
# range) must never feed the circuit breaker, or one bad video would block every proxied download.
_PI_CONNECTIVITY_ERROR_PATTERN = re.compile(
  r"\b(403|429)\b|connection refused|socks\w*|timed? ?out", re.IGNORECASE,
)


async def _record_pi_download_outcome(apply_proxy: bool, ok: bool, error_message: str | None = None) -> None:
  """Feeds the shared circuit breaker. No-op for a download that did not use the proxy. The admin gets
  one e-mail per opening (task_queue.circuit_breaker_should_alert)."""
  if not apply_proxy:
    return
  if ok:
    await task_queue.circuit_breaker_record_success(task_queue.RESOURCE_PI_DOWNLOAD)
    return
  if not _PI_CONNECTIVITY_ERROR_PATTERN.search(error_message or ""):
    return
  result = await task_queue.circuit_breaker_record_failure(task_queue.RESOURCE_PI_DOWNLOAD)
  if result["just_opened"] and await task_queue.circuit_breaker_should_alert(
    task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS,
  ):
    await send_pi_circuit_breaker_alert(task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_OPEN_SECONDS)


async def _download_one_variant(
  source_id: str, url: str, work_dir: str,
  requested_start: float, requested_end: float, audio_language: str | None,
  apply_proxy: bool, use_whole: bool, source_duration: float | None,
  max_height: int, faststart: bool = False, label: str = "download",
) -> str:
  """Downloads ONE variant (source, Gemini or proxy) capped at `max_height`. `use_whole` and
  `source_duration` are decided once upstream so that all variants cover the same time range.

  `work_dir` is emptied first: yt-dlp only checks that the output file exists, so it would reuse a
  truncated file left by a killed worker. Each call is a fresh attempt with its own folder.
  `label` identifies the variant in the yt-dlp logs.

  Each producer (yt_dlp.download, ffmpeg.cut_copy) validates its own output."""
  shutil.rmtree(work_dir, ignore_errors=True)
  os.makedirs(work_dir, exist_ok=True)

  requested_seconds = requested_end - requested_start
  try:
    if use_whole:
      source_file, _sections_used = await yt_dlp.download(
        source_id, url, work_dir, faststart=faststart,
        apply_proxy=apply_proxy, allow_full_fallback=True, audio_language=audio_language,
        prefer_h264=True, max_height=max_height, label=label,
      )
      covers_whole_file = requested_start <= 0.5 and (source_duration is None or requested_end >= source_duration - 0.5)
      if not covers_whole_file:
        cut_path = os.path.join(work_dir, "cut.mp4")
        await ffmpeg.cut_copy(
          source_id, source_file, _fmt_hhmmss(requested_start), int(requested_seconds) + 2, cut_path,
        )
        os.remove(source_file)
        source_file = cut_path
    else:
      source_file, _sections_used = await yt_dlp.download(
        source_id, url, work_dir,
        start_time=_fmt_hhmmss(requested_start), duration=int(requested_seconds), faststart=faststart,
        apply_proxy=apply_proxy, allow_full_fallback=False, audio_language=audio_language,
        prefer_h264=True, max_height=max_height, label=label,
      )
  except asyncio.CancelledError:
    raise
  except Exception as e:
    await _record_pi_download_outcome(apply_proxy, ok=False, error_message=str(e))
    raise
  await _record_pi_download_outcome(apply_proxy, ok=True)
  return source_file


# The longest download, so the most exposed to a CDN token expiring on the way. yt-dlp retries
# fragments with the same URLs, which cannot revive a dead token; a new extraction can.
_RAW_DOWNLOAD_MAX_ATTEMPTS = 3


_RAW_DOWNLOAD_RETRY_DELAY_SECONDS = 5.0


async def _download_raw_with_retries(
  source_id: str, url: str, work_dir: str,
  requested_start: float, requested_end: float, audio_language: str | None,
  apply_proxy: bool, use_whole: bool, source_duration: float | None,
) -> str:
  last_exc: Exception | None = None
  for attempt in range(1, _RAW_DOWNLOAD_MAX_ATTEMPTS + 1):
    try:
      return await _download_one_variant(
        source_id, url, work_dir, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration, max_height=1080, faststart=False, label="raw",
      )
    except yt_dlp.RangeDownloadError:
      # Not transient: the platform or format does not support this cut.
      raise
    except asyncio.CancelledError:
      raise
    except Exception as e:
      last_exc = e
      if attempt == _RAW_DOWNLOAD_MAX_ATTEMPTS:
        raise
      print(
        f"[clipper] source={source_id} raw 1080p échoué (tentative {attempt}/{_RAW_DOWNLOAD_MAX_ATTEMPTS}), "
        f"nouvelle extraction dans {_RAW_DOWNLOAD_RETRY_DELAY_SECONDS:.0f}s : {e}"
      )
      # Start the new extraction from a clean folder, without the previous partial fragments.
      for f in os.listdir(work_dir):
        try:
          os.remove(os.path.join(work_dir, f))
        except OSError:
          pass
      await asyncio.sleep(_RAW_DOWNLOAD_RETRY_DELAY_SECONDS)
  raise last_exc  # pragma: no cover (the loop always raises before)


async def _download_range(
  source_id: str, url: str, platform: str,
  requested_start: float, requested_end: float, source_output: str,
  audio_language: str | None = None, work_dir: str | None = None,
) -> str | None:
  """Single download, variants being re-encoded locally: used by platforms without native variants and
  by a retry of `download` alone.

  `source_output` (1080p at most) is TEMPORARY and disappears with the run's working folder."""
  await clipper_store.update_source(source_id, status=clipper_store.DOWNLOADING,
                                     message="Téléchargement en cours...")

  apply_proxy = platform in YTDLP_PROXY_PLATFORMS
  # Own subfolder: _download_one_variant empties it on every attempt.
  dl_dir = os.path.join(work_dir or os.path.dirname(source_output), "_dl_range")
  requested_seconds = requested_end - requested_start

  # Range downloads were only measured to be throttled on YouTube (download_strategy.py).
  use_whole = False
  source_duration = None
  if platform == "youtube":
    use_whole, source_duration = await _should_download_whole_video(
      url, apply_proxy, audio_language, requested_seconds,
    )

  try:
    source_file = await _download_one_variant(
      source_id, url, dl_dir, requested_start, requested_end, audio_language,
      apply_proxy, use_whole, source_duration, max_height=1080, faststart=False, label="download",
    )
  except yt_dlp.RangeDownloadError:
    raise ClipperError(
      "RANGE_UNSUPPORTED_PLATFORM",
      "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
    )
  except RuntimeError as e:
    raise map_download_error(str(e))

  os.makedirs(os.path.dirname(source_output), exist_ok=True)
  shutil.move(source_file, source_output)
  shutil.rmtree(dl_dir, ignore_errors=True)

  # Shown in steps.download.message, to admins and users.
  codec, height = await ffmpeg.probe_video_stream(source_output)
  return f"Codec vidéo : {codec or '?'} ({height or '?'}p)" if codec else None


async def download_proxy_720p(
  source_id: str, url: str, platform: str, requested_start: float, requested_end: float,
  audio_language: str | None, work_dir: str, proxy_output: str,
) -> None:
  """Rebuilds the 720p proxy of a source whose files expired, without touching its status or calling any
  AI (services/source_restore.py). On YouTube, the native 720p variant; otherwise, and when that
  format is missing, a temporary 1080p download in `work_dir` from which the proxy is derived."""
  apply_proxy = platform in YTDLP_PROXY_PLATFORMS
  use_whole, source_duration = False, None
  if platform == "youtube":
    use_whole, source_duration = await _should_download_whole_video(
      url, apply_proxy, audio_language, requested_end - requested_start,
    )
  os.makedirs(os.path.dirname(proxy_output), exist_ok=True)

  if platform == "youtube":
    native_dir = os.path.join(work_dir, "_dl_proxy")
    try:
      native = await _download_one_variant(
        source_id, url, native_dir, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration, max_height=720, faststart=True, label="720p",
      )
      shutil.move(native, proxy_output)
      return
    except asyncio.CancelledError:
      raise
    except Exception as e:
      print(f"[clipper] source={source_id} 720p natif indisponible pour la restauration, repli transitoire : {e}")

  try:
    source_file = await _download_raw_with_retries(
      source_id, url, os.path.join(work_dir, "_dl_source"), requested_start, requested_end, audio_language,
      apply_proxy, use_whole, source_duration,
    )
  except yt_dlp.RangeDownloadError:
    raise ClipperError(
      "RANGE_UNSUPPORTED_PLATFORM",
      "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
    )
  except RuntimeError as e:
    raise map_download_error(str(e))
  await ffmpeg.make_proxy_720p(source_id, source_file, proxy_output, threads=CLIPPER_PROXY_FFMPEG_THREADS or None)


async def _start_youtube_variant_downloads(
  source_id: str, work_dir: str, url: str,
  requested_start: float, requested_end: float, source_output: str, audio_language: str | None,
  need_lowres_native: bool = True, need_proxy_native: bool = True,
) -> tuple["asyncio.Task | None", str | None, str | None]:
  """Downloads natively, in parallel, the two variants needed (360p for Gemini, 720p for the player),
  which avoids re-encoding them. No 1080p in the normal case: renders download their own segments.

  If YouTube lacks one of these formats (a vertical video, for instance), a temporary 1080p download
  (`source_output`) starts in the background; the caller derives the missing variant from it.
  Returns (fallback task or None, native 360p, native 720p).

  need_lowres_native / need_proxy_native: False when the caller already has a valid file."""
  await clipper_store.update_source(source_id, status=clipper_store.DOWNLOADING, message="Téléchargement en cours...")
  await clipper_store.step_start(source_id, "download")

  apply_proxy = "youtube" in YTDLP_PROXY_PLATFORMS
  requested_seconds = requested_end - requested_start
  use_whole, source_duration = await _should_download_whole_video(url, apply_proxy, audio_language, requested_seconds)

  raw_dir = os.path.join(work_dir, "_dl_raw")
  low_dir = os.path.join(work_dir, "_dl_low")
  proxy_dir = os.path.join(work_dir, "_dl_proxy")
  dirs_needed = []
  if need_lowres_native:
    dirs_needed.append(low_dir)
  if need_proxy_native:
    dirs_needed.append(proxy_dir)
  for d in dirs_needed:
    os.makedirs(d, exist_ok=True)

  async def _best_effort(dir_: str, max_height: int, faststart: bool, label: str) -> str | None:
    try:
      return await _download_one_variant(
        source_id, url, dir_, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration, max_height=max_height, faststart=faststart, label=label,
      )
    except Exception as e:
      print(f"[clipper] source={source_id} variante {max_height}p indisponible nativement, repli sur réencodage local : {e}")
      shutil.rmtree(dir_, ignore_errors=True)
      return None

  async def _skip(dir_: str) -> None:
    shutil.rmtree(dir_, ignore_errors=True)
    return None

  lowres_native, proxy_native = await asyncio.gather(
    _best_effort(low_dir, 360, False, label="360p") if need_lowres_native else _skip(low_dir),
    _best_effort(proxy_dir, 720, True, label="720p") if need_proxy_native else _skip(proxy_dir),
  )

  needs_fallback = (need_lowres_native and lowres_native is None) or (need_proxy_native and proxy_native is None)
  if not needs_fallback:
    await clipper_store.step_done(source_id, "download", message="Variantes natives 360p/720p.")
    return None, lowres_native, proxy_native

  async def _source_and_place() -> None:
    os.makedirs(raw_dir, exist_ok=True)
    try:
      source_file = await _download_raw_with_retries(
        source_id, url, raw_dir, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration,
      )
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = (
        ClipperError(
          "RANGE_UNSUPPORTED_PLATFORM",
          "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
        ) if isinstance(e, yt_dlp.RangeDownloadError) else
        map_download_error(str(e)) if isinstance(e, RuntimeError) else
        ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      )
      await clipper_store.step_failed(source_id, "download", err.code, err.message)
      raise err
    os.makedirs(os.path.dirname(source_output), exist_ok=True)
    shutil.move(source_file, source_output)
    shutil.rmtree(raw_dir, ignore_errors=True)

  return asyncio.create_task(_source_and_place()), lowres_native, proxy_native


async def _settle_source_download(source_id: str, source_task: "asyncio.Task | None") -> None:
  """Waits for the temporary fallback download, if one was started.

  Not critical here: the steps that depend on it wait for it themselves and handle its failure. This
  only keeps the task from being orphaned and marks `download` done. An error is already recorded on
  the step by _start_youtube_variant_downloads."""
  if source_task is None:
    return
  try:
    await source_task
  except asyncio.CancelledError:
    raise
  except Exception as e:
    message = e.message if isinstance(e, ClipperError) else (str(e) or "Erreur interne inattendue.")
    print(f"[clipper] source={source_id} téléchargement de repli indisponible (non bloquant ici) : {message}")
    return
  await clipper_store.step_done(source_id, "download", message="Téléchargement de repli (transitoire).")


async def _should_download_whole_video(
  url: str, apply_proxy: bool, audio_language: str | None, requested_seconds: float,
) -> tuple[bool, float | None]:
  """On YouTube, whether to download the whole video (fast) and cut it locally instead of asking for the
  range (throttled). Any missing measurement keeps the range download.

  Returns (use_whole, total duration or None)."""
  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=apply_proxy)
  except RuntimeError:
    return False, None

  duration = info.get("duration")
  probe_url = pick_probe_url(info)
  if not duration or not probe_url:
    return False, duration

  bitrate = estimate_format_bitrate_bps(info, audio_language)
  proxy = os.getenv("YTDLP_PROXY", "") if apply_proxy else ""
  throughput = await measure_throughput_bps(probe_url, proxy or None)

  use_whole = should_download_whole(duration, requested_seconds, bitrate, throughput, CLIPPER_MAX_ANALYSIS_SECONDS)
  return use_whole, duration
