import asyncio

# Measured YouTube throttling of range downloads (ffmpeg as downloader): about 1.7x real time,
# imposed by the server.
SECTION_THROTTLE_MULTIPLIER = 1.7

# Fixed overhead of a full download: metadata, merge and local cut.
WHOLE_DOWNLOAD_OVERHEAD_SECONDS = 8.0

_PROBE_RANGE_BYTES = 2 * 1024 * 1024  # 2 MB: enough for a reliable measure
_PROBE_TIMEOUT_SECONDS = 8


def _is_byte_rangeable(f: dict) -> bool:
  """A real direct http(s) stream, not an HLS or DASH manifest, whose URL points to a playlist and would
  distort the throughput estimate."""
  return f.get("protocol") == "https"


def estimate_format_bitrate_bps(info: dict, audio_language: str | None) -> float | None:
  """Estimates the byte rate of the likely video and audio pair from yt-dlp's `formats`. Approximate:
  enough to choose a strategy, not to pick the actual format."""
  formats = info.get("formats") or []

  video_candidates = [
    f for f in formats
    if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")
    and (f.get("height") or 0) <= 720 and f.get("tbr") and _is_byte_rangeable(f)
  ]
  audio_candidates = [
    f for f in formats
    if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none") and f.get("abr")
    and _is_byte_rangeable(f)
  ]
  if audio_language:
    lang_matches = [f for f in audio_candidates if f.get("language") == audio_language]
    if lang_matches:
      audio_candidates = lang_matches

  if not video_candidates or not audio_candidates:
    return None

  video_kbps = max(f["tbr"] for f in video_candidates)
  audio_kbps = max(f["abr"] for f in audio_candidates)
  return (video_kbps + audio_kbps) * 1000 / 8


def pick_probe_url(info: dict) -> str | None:
  """URL of a representative video format (720p or less), used to measure real throughput; video is the
  heaviest stream."""
  formats = info.get("formats") or []
  video_candidates = [
    f for f in formats
    if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")
    and (f.get("height") or 0) <= 720 and f.get("tbr") and f.get("url") and _is_byte_rangeable(f)
  ]
  if not video_candidates:
    return None
  return max(video_candidates, key=lambda f: f["tbr"])["url"]


def should_download_whole(
  duration: float,
  requested_seconds: float,
  estimated_bitrate_bps: float | None,
  measured_throughput_bps: float | None,
  max_analysis_seconds: float,
) -> bool:
  """Whether to download the whole video and cut it locally instead of the throttled range.
  Never beyond max_analysis_seconds, whatever the estimate (disk and bandwidth guard)."""
  if duration is None or duration > max_analysis_seconds:
    return False
  if not estimated_bitrate_bps or not measured_throughput_bps:
    return False  # no measure available: keep the default path rather than guess

  time_whole = (estimated_bitrate_bps * duration) / measured_throughput_bps + WHOLE_DOWNLOAD_OVERHEAD_SECONDS
  time_section = requested_seconds / SECTION_THROTTLE_MULTIPLIER
  return time_whole < time_section


async def measure_throughput_bps(url: str, proxy: str | None) -> float | None:
  """Real throughput (bytes/s) on this network path, through the same proxy, from a 2 MB sample.
  None if it fails; the caller then keeps the default path."""
  if not url.lower().startswith(("https://", "http://")):
    return None
  cmd = [
    "curl", "-s", "-o", "/dev/null", "-w", "%{speed_download}",
    "--proto", "=http,https",                  # never a local file or another protocol
    "--max-time", str(_PROBE_TIMEOUT_SECONDS),
    "-r", f"0-{_PROBE_RANGE_BYTES - 1}",
  ]
  if proxy:
    cmd += ["--proxy", proxy]
  cmd += ["--", url]                           # never read as an option

  try:
    process = await asyncio.create_subprocess_exec(
      *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await asyncio.wait_for(process.communicate(), timeout=_PROBE_TIMEOUT_SECONDS + 2)
  except (asyncio.TimeoutError, OSError):
    return None

  try:
    speed = float(stdout.decode().strip())
  except ValueError:
    return None
  return speed if speed > 0 else None
