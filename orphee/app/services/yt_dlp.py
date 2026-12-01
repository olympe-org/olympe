import asyncio
import json
import os
import re
import time
import urllib.parse
import weakref

import psutil

from .. import config
from ..job_store import register_process, unregister_process, update_job, DOWNLOADING
from . import ffmpeg
from .platform import detect_platform
from .safe_links import check_link
from .languages import language_label

_FORMAT = (
  "best[protocol*=m3u8][height<=720]"
  "/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]"
  "/bestvideo[height<=720]+bestaudio"
  "/best[height<=720][ext=mp4]"
  "/best[height<=720]"
)


def _build_format(audio_language: str | None) -> str:
  """Default format, unless a specific audio language is requested.

  Combined HLS formats cannot select an alternative audio track (dubbed tracks only exist among the
  separate DASH formats), so a specific language skips that choice and keeps the same fallbacks."""
  if not audio_language:
    return _FORMAT
  return (
    f"bestvideo[height<=720]+bestaudio[language={audio_language}]"
    "/bestvideo[height<=720]+bestaudio"
    "/best[height<=720][ext=mp4]"
    "/best[height<=720]"
  )


def _build_clipper_format(audio_language: str | None, max_height: int = 1080) -> str:
  """Clipper format: resolution wins over codec, H.264 being preferred at equal resolution. This is done
  with --format-sort (_CLIPPER_FORMAT_SORT): a [vcodec=...] filter would fix the codec first and pick
  an H.264 480p over an AV1 1080p.

  max_height: resolution cap, also used to download the 360p and 720p variants natively."""
  if audio_language:
    return (
      f"bestvideo[height<={max_height}]+bestaudio[language={audio_language}]"
      f"/bestvideo[height<={max_height}]+bestaudio"
      f"/best[height<={max_height}][ext=mp4]"
      f"/best[height<={max_height}]"
    )
  return (
    f"bestvideo[height<={max_height}]+bestaudio"
    f"/best[protocol*=m3u8][height<={max_height}]"
    f"/bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]"
    f"/best[height<={max_height}][ext=mp4]"
    f"/best[height<={max_height}]"
  )


# "res" is repeated first: custom -S fields come before yt-dlp's defaults, so without it "codec"
# would outrank resolution (by default yt-dlp prefers AV1 to H.264 at equal resolution).
#
# proto: yt-dlp prefers HLS to DASH at equal quality. For long downloads we want the opposite, since
# HLS tokens can expire from one fragment to the next.
_CLIPPER_FORMAT_SORT = "res,codec:avc1:vp9:av01,proto:http_dash_segments,https,m3u8_native,m3u8"


# A plain download keeps the best video within the asked height, whatever its codec — except on
# TikTok: there the 1080p often exists in HEVC only, which many players cannot read. H.264 is taken
# first, even in a lower resolution. TikTok also offers a WATERMARKED file in H.264: it is not one of
# these choices. Without any other H.264, the choice is the usual one (the video still downloads).
_ANY_CODEC = "bv*+ba/b"
_TIKTOK_H264_FIRST = (
  "b[vcodec^=h264][format_note!*=?watermarked]/b[vcodec^=avc][format_note!*=?watermarked]/" + _ANY_CODEC
)


# Only these sites' readers: yt-dlp's "generic" one, which opens ANY page, is off. It also stops a
# supported site's page from sending yt-dlp on to another address.
_EXTRACTORS = r"youtube.*,tiktok.*,vm\.tiktok,instagram.*,twitch.*"


def command(options: list[str], target: str) -> list[str]:
  """EVERY yt-dlp command is built here. `--` comes right before the target: whatever it contains, it
  is never read as an option. `target`: a link that passed check_link, or a "ytsearchN:…" search."""
  return ["yt-dlp", "--ignore-config", "--use-extractors", _EXTRACTORS, *options, "--", target]


def _kill_tree(process) -> None:
  try:
    parent = psutil.Process(process.pid)
    for child in parent.children(recursive=True):      # yt-dlp starts helpers (JavaScript, ffmpeg)
      child.kill()
  except (psutil.NoSuchProcess, AttributeError):
    pass
  try:
    process.kill()
  except ProcessLookupError:
    pass


# Link readings at the same time, per process, whoever asks (one semaphore per event loop).
_reading_slots: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


async def _read_info(url: str, proxy: str) -> dict:
  """The JSON yt-dlp gives about one (already checked) link, within a time limit."""
  loop = asyncio.get_running_loop()
  slots = _reading_slots.get(loop)
  if slots is None:
    slots = _reading_slots[loop] = asyncio.Semaphore(config.LINK_READ_CONCURRENCY)
  options = ["--dump-json", "--no-warnings", "--no-playlist", "--skip-download"]
  if proxy:
    options += ["--proxy", proxy]
  async with slots:
    process = await asyncio.create_subprocess_exec(
      *command(options, url), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
      stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=config.LINK_READ_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
      raise RuntimeError(f"yt-dlp a dépassé {config.LINK_READ_TIMEOUT_SECONDS} s (timed out)") from None
    finally:
      if process.returncode is None:
        _kill_tree(process)
        await process.wait()
  if process.returncode != 0:
    error = stderr.decode(errors="replace").strip().splitlines()[-1] if stderr else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp a échoué à lire les infos de la vidéo : {error}")
  lines = stdout.decode(errors="replace").strip().splitlines()
  if not lines:
    raise RuntimeError("yt-dlp n'a renvoyé aucune information pour cette vidéo.")
  return json.loads(lines[0])


def parse_seconds(time_str: str) -> float:
  parts = [float(p) for p in time_str.strip().split(":")]
  if len(parts) == 3:
    return parts[0] * 3600 + parts[1] * 60 + parts[2]
  if len(parts) == 2:
    return parts[0] * 60 + parts[1]
  return parts[0]


def _fmt_time(seconds: float) -> str:
  h = int(seconds // 3600)
  m = int((seconds % 3600) // 60)
  s = seconds % 60
  return f"{h:02d}:{m:02d}:{s:06.3f}"


# Progress lines closer together than this are not logged (--newline writes one per fragment).
# Other lines (warnings, errors, destinations) are always logged.
_PROGRESS_LOG_THROTTLE_SECONDS = 5.0


async def _run_ytdlp(cmd: list[str], job_id: str, label: str | None = None,
                     on_line=None) -> tuple[int, bytes]:
  """Runs yt-dlp and logs each line with the elapsed time.

  The stream limit is raised above asyncio's 64 KiB: an unterminated progress output would otherwise
  raise LimitOverrunError on a large file.

  `label` identifies the variant in the log prefix, as several downloads share one job_id."""
  tag = f"[yt-dlp][{job_id}]" + (f"[{label}]" if label else "")
  process = await asyncio.create_subprocess_exec(
    *cmd,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.STDOUT,
    limit=8 * 1024 * 1024,
  )
  register_process(job_id, process)

  start = time.monotonic()
  last_progress_print = -_PROGRESS_LOG_THROTTLE_SECONDS
  lines = []
  async for raw_line in process.stdout:
    line = raw_line.decode(errors="replace").rstrip()
    lines.append(line)
    if on_line is not None:
      on_line(line)       # every line, before the log throttle
    elapsed = time.monotonic() - start
    if line.startswith("[download]") and "%" in line:
      if elapsed - last_progress_print < _PROGRESS_LOG_THROTTLE_SECONDS:
        continue
      last_progress_print = elapsed
    print(f"{tag}[{elapsed:6.2f}s] {line}")

  returncode = await process.wait()
  unregister_process(job_id, process)
  print(f"{tag} terminé en {time.monotonic() - start:.2f}s (code={returncode})")
  return returncode, "\n".join(lines).encode()


class RangeDownloadError(RuntimeError):
  """A range download (--download-sections) failed.

  Separate from RuntimeError so that callers refusing a full-video fallback
  (allow_full_fallback=False) can turn it into a dedicated error."""


async def download(job_id: str, url: str, output_dir: str,
                   start_time: str | None = None,
                   duration: int | None = None,
                   faststart: bool = False,
                   apply_proxy: bool = True,
                   allow_full_fallback: bool = True,
                   audio_language: str | None = None,
                   prefer_h264: bool = False,
                   max_height: int = 1080,
                   label: str | None = None,
                   audio_only: bool = False,
                   best_height: int | None = None,
                   audio_quality: str = "5",
                   on_line=None) -> tuple[str, bool]:
  """Downloads a video with yt-dlp (YouTube, Instagram, TikTok, Vimeo...).

  audio_only: only the audio track (mp3), for instance to transcribe an extract whose local files
  expired. Ignores max_height and prefer_h264.

  faststart: put the file index (moov atom) first for progressive playback.

  apply_proxy: False ignores YTDLP_PROXY and FFMPEG_HTTP_PROXY, for platforms that do not need the
  residential proxy and for local development.

  allow_full_fallback: False makes a failed range raise RangeDownloadError instead of downloading
  the whole video.

  audio_language: preferred audio track, already checked by the caller with list_audio_tracks().

  prefer_h264: prefer H.264 to AV1 or VP9 when available; the clipper decodes its source many times.

  max_height: resolution cap, ignored without prefer_h264.

  label: variant name in the logs (_run_ytdlp).

  best_height: quality asked by a plain download. yt-dlp's `res:N` sort compares the SHORT side (a
  1080x1920 video is 1080p): the best resolution not above N, else the closest one above.

  on_line: called with each output line (progress)."""
  url = check_link(url)
  update_job(job_id, status=DOWNLOADING, message="Téléchargement en cours...")

  output_template = os.path.join(output_dir, "%(title)s.%(ext)s")

  if audio_only:
    format_selector = (f"bestaudio[language={audio_language}]/bestaudio/best" if audio_language else "bestaudio/best")
  elif best_height is not None:
    format_selector = _TIKTOK_H264_FIRST if detect_platform(url) == "tiktok" else _ANY_CODEC
  else:
    format_selector = _build_clipper_format(audio_language, max_height) if prefer_h264 else _build_format(audio_language)
  base_cmd = [
    "-v",
    "--no-playlist",
    # One progress line per update: without it progress is written with bare \r and the line reader
    # would see one endless line.
    "--newline",
    "--format", format_selector,
    "--merge-output-format", "mp4",
    # Retries per fragment, with a growing pause so that the CDN has a chance to renew a token. The real
    # safety net is a whole new extraction by the caller (_download_raw_with_retries).
    "--retries", "10",
    "--fragment-retries", "10",
    "--retry-sleep", "fragment:exp=1:10",
    "--concurrent-fragments", "4",
    "--force-ipv4",
    "--output", output_template,
  ]
  if audio_only:
    base_cmd += ["--extract-audio", "--audio-format", "mp3", "--audio-quality", audio_quality]
  elif best_height is not None:
    base_cmd += ["--format-sort", _CLIPPER_FORMAT_SORT.replace("res,", f"res:{best_height},", 1)]
  elif prefer_h264:
    base_cmd += ["--format-sort", _CLIPPER_FORMAT_SORT]

  proxy = os.getenv("YTDLP_PROXY", "") if apply_proxy else ""
  if proxy:
    base_cmd += ["--proxy", proxy]

  # FFMPEG_HTTP_PROXY is only the bridge to YTDLP_PROXY (privoxy): without YTDLP_PROXY the bridge
  # leads nowhere and ffmpeg gets "Connection refused" (docker-compose always sets the variable).
  ffmpeg_proxy = os.getenv("FFMPEG_HTTP_PROXY", "") if proxy else ""
  if ffmpeg_proxy:
    # ffmpeg, the external downloader for range cuts on non-HLS formats, cannot speak SOCKS5: it goes
    # through privoxy, which relays to the same residential proxy.
    base_cmd += ["--downloader-args", f"ffmpeg_i:-http_proxy {ffmpeg_proxy}"]

  if faststart:
    # The proxy is set both for the external ffmpeg downloader and for yt-dlp's own merger, since
    # either may be used depending on the format.
    base_cmd += ["--downloader-args", "ffmpeg_o:-movflags +faststart"]
    base_cmd += ["--postprocessor-args", "Merger+ffmpeg_o:-movflags +faststart"]

  sections_args = []
  if start_time is not None and duration is not None:
    start_s = parse_seconds(start_time)
    end_s = start_s + duration + 2
    sections_args = ["--download-sections", f"*{_fmt_time(start_s)}-{_fmt_time(end_s)}"]

  def _clear_dir():
    for f in os.listdir(output_dir):
      os.remove(os.path.join(output_dir, f))

  sections_used = False
  watch = {"on_line": on_line} if on_line is not None else {}
  returncode, output = await _run_ytdlp(command(base_cmd + sections_args, url), job_id, label=label, **watch)

  if returncode == 0 and sections_args:
    sections_used = True
  elif returncode != 0 and sections_args:
    if not allow_full_fallback:
      error = output.decode().strip().splitlines()[-1] if output else "Erreur inconnue"
      raise RangeDownloadError(f"Téléchargement par plage impossible : {error}")
    print("[yt-dlp] --download-sections a échoué, retry sans sections")
    _clear_dir()
    returncode, output = await _run_ytdlp(command(base_cmd, url), job_id, label=label, **watch)

  if returncode != 0:
    error = output.decode().strip().splitlines()[-1] if output else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp a échoué : {error}")

  extension = ".mp3" if audio_only else ".mp4"
  files = [f for f in os.listdir(output_dir) if f.endswith(extension)]
  if not files:
    raise RuntimeError(f"yt-dlp n'a produit aucun fichier {extension[1:]}.")

  result_path = os.path.join(output_dir, files[0])
  # yt-dlp only checks that the output exists: an interrupted merge can leave a truncated file under
  # the final name, so the file is validated.
  await ffmpeg.ensure_valid_media(result_path)
  return result_path, sections_used


async def get_video_info(url: str) -> dict:
  """A video's metadata (title, duration, thumbnail), without downloading it."""
  info = await _read_info(check_link(url), os.getenv("YTDLP_PROXY", ""))
  thumbnail = info.get("thumbnail")
  if not thumbnail and info.get("thumbnails"):
    thumbnail = info["thumbnails"][-1].get("url")

  return {
    "title": info.get("title"),
    "duration": info.get("duration"),
    "thumbnail": thumbnail,
    "channel": info.get("channel") or info.get("uploader"),
    "webpage_url": info.get("webpage_url"),
  }


async def get_source_info(url: str, apply_proxy: bool = True) -> dict:
  """Extended metadata for the clipper (channel, live flag, canonical URL), used for credits and to
  refuse live streams. Separate from get_video_info so that its answer keeps its shape."""
  url = check_link(url)
  info = await _read_info(url, os.getenv("YTDLP_PROXY", "") if apply_proxy else "")
  thumbnail = info.get("thumbnail")
  if not thumbnail and info.get("thumbnails"):
    thumbnail = info["thumbnails"][-1].get("url")

  return {
    "id":               info.get("id"),
    "view_count":       info.get("view_count"),
    "upload_date":      info.get("upload_date"),
    "timestamp":        info.get("timestamp"),
    "title":           info.get("title"),
    "duration":         info.get("duration"),
    "thumbnail":        thumbnail,
    "is_live":          bool(info.get("is_live") or info.get("live_status") == "is_live"),
    "webpage_url":      info.get("webpage_url") or url,
    "channel_id":       info.get("channel_id") or info.get("uploader_id"),
    "channel_name":     info.get("channel") or info.get("uploader"),
    "extractor":        info.get("extractor_key") or info.get("extractor"),
    "audio_tracks":     list_audio_tracks(info),
    "formats":          info.get("formats") or [],
  }


def _track_signal(fmt: dict) -> bool | None:
  """True: the format says it is the original track; False: dubbed; None: no signal.

  Combines signals that are not reliable alone: the `acont` tag in the stream URL (URL-encoded),
  then format_note. language_preference is compared across tracks elsewhere."""
  decoded_url = urllib.parse.unquote(fmt.get("url") or "")
  if re.search(r"acont=original", decoded_url):
    return True
  if re.search(r"acont=dubbed", decoded_url):
    return False

  note = (fmt.get("format_note") or "").lower()
  if "original" in note:
    return True
  if "dubbed" in note:
    return False

  return None


def list_audio_tracks(info: dict) -> list[dict]:
  """Audio tracks of a video, from yt-dlp's raw `formats` (no network call).

  Returns [{"code", "label", "is_original"}]. A video without dubbing metadata has a single track
  marked original."""
  audio_formats = [
    f for f in (info.get("formats") or [])
    if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")
  ]
  if not audio_formats:
    return [{"code": None, "label": language_label(None), "is_original": True}]

  by_lang: dict[str | None, dict] = {}
  for f in audio_formats:
    code = f.get("language")
    group = by_lang.setdefault(code, {"code": code, "signal": None, "language_preference": None})
    signal = _track_signal(f)
    if signal is not None and group["signal"] is None:
      group["signal"] = signal
    pref = f.get("language_preference")
    if pref is not None and (group["language_preference"] is None or pref > group["language_preference"]):
      group["language_preference"] = pref

  if len(by_lang) == 1:
    (only,) = by_lang.values()
    return [{"code": only["code"], "label": language_label(only["code"]), "is_original": True}]

  if any(g["signal"] is not None for g in by_lang.values()):
    return [
      {"code": g["code"], "label": language_label(g["code"]), "is_original": bool(g["signal"])}
      for g in by_lang.values()
    ]

  # Last resort: the track with the highest language preference counts as the original.
  prefs = [g["language_preference"] for g in by_lang.values() if g["language_preference"] is not None]
  best_pref = max(prefs) if prefs else None
  return [
    {"code": g["code"], "label": language_label(g["code"]),
     "is_original": best_pref is not None and g["language_preference"] == best_pref}
    for g in by_lang.values()
  ]


async def search_entries(query: str, count: int, timeout: float) -> list[dict]:
  """The first `count` YouTube results for `query`, as yt-dlp returns them (`ytsearch`, flat listing:
  nothing is downloaded), through the Pi's proxy when YTDLP_PROXY is set.

  Raises RuntimeError (with yt-dlp's message) on failure or after `timeout` seconds."""
  options = ["--flat-playlist", "--dump-json", "--no-warnings"]
  proxy = os.getenv("YTDLP_PROXY", "")
  if proxy:
    options += ["--proxy", proxy]
  # The words searched follow "ytsearchN:" and come after "--": they cannot be an option or an address.
  cmd = command(options, f"ytsearch{int(count)}:{query}")

  process = await asyncio.create_subprocess_exec(
    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
  )
  try:
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
  except asyncio.TimeoutError:
    process.kill()
    await process.wait()
    raise RuntimeError(f"yt-dlp search a dépassé {timeout:.0f} s (timed out)")

  if process.returncode != 0:
    error = stderr.decode().strip().splitlines()[-1] if stderr else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp search a échoué : {error}")

  return [json.loads(line) for line in stdout.decode().splitlines() if line.strip()]
