"""Plain downloads: the qualities offered, the quality obtained, and the progress read from yt-dlp's
output. Pure functions (no database, no network)."""
import math
import re
from typing import Optional

QUALITY_1080P, QUALITY_720P, QUALITY_AUDIO = "1080p", "720p", "audio"
QUALITIES = (QUALITY_1080P, QUALITY_720P, QUALITY_AUDIO)
DEFAULT_QUALITY = QUALITY_1080P
MEDIA_VIDEO, MEDIA_AUDIO = "video", "audio"
DOWNLOAD_LIMIT_REACHED = "DOWNLOAD_LIMIT_REACHED"
DOWNLOAD_TOTAL_DURATION_REACHED = "DOWNLOAD_TOTAL_DURATION_REACHED"
PASSAGE_INVALID = "PASSAGE_INVALID"
PASSAGE_TOO_LONG = "PASSAGE_TOO_LONG"
PASSAGE_OUT_OF_RANGE = "PASSAGE_OUT_OF_RANGE"


def needs_passage(platform: str, source_duration: Optional[float], max_full_seconds: int) -> bool:
  """Whether this video can only be downloaded as a passage: it is longer than the limit, or its
  duration is unknown. Instagram often gives none, and without it no passage can be chosen: the
  whole video is accepted there, then measured once downloaded."""
  if source_duration:
    return source_duration > max_full_seconds
  return platform != "instagram"


def passage_start(start_time: str) -> Optional[float]:
  """The start of a passage in seconds ("90", "01:30", "00:01:30"), None when it cannot be read."""
  parts = start_time.strip().split(":")
  if len(parts) > 3:
    return None
  total = 0.0
  for part in parts:
    try:
      value = float(part)
    except ValueError:
      return None
    if not 0 <= value < float("inf"):
      return None
    total = total * 60 + value
  return total


def counted_seconds(passage_seconds: Optional[int], start_seconds: Optional[float],
                    source_duration: Optional[float], max_full_seconds: int) -> int:
  """What one download weighs in the account's total: what it will produce. A passage that runs past
  the end counts only what exists; an unknown duration counts as the longest video allowed."""
  if passage_seconds is not None:
    if source_duration:
      return max(1, math.ceil(min(passage_seconds, source_duration - (start_seconds or 0))))
    return passage_seconds
  return math.ceil(source_duration) if source_duration else max_full_seconds


def clock(seconds: float) -> str:
  """"0:19", "1:00:00": a duration or a position, as a person reads it."""
  total = int(seconds)
  hours, minutes, rest = total // 3600, total % 3600 // 60, total % 60
  return f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"{minutes}:{rest:02d}"


def target_height(quality: str) -> Optional[int]:
  """Resolution asked of yt-dlp (None for audio)."""
  return None if quality == QUALITY_AUDIO else int(quality.rstrip("p"))


def media_type(quality: Optional[str]) -> str:
  return MEDIA_AUDIO if quality == QUALITY_AUDIO else MEDIA_VIDEO


def obtained_quality(width: Optional[int], height: Optional[int]) -> Optional[str]:
  """The quality of the file actually produced, from its SHORT side (a 1080x1920 vertical video is
  1080p). None when the dimensions are unknown: never guessed."""
  if not width or not height:
    return None
  return f"{min(width, height)}p"


# ── Progress ─────────────────────────────────────────────────────────────────

_FORMATS_LINE = re.compile(r"Downloading \d+ format\(s\): (\S+)")
_PERCENT_LINE = re.compile(r"^\[download\]\s+(\d+(?:\.\d+)?)% of")
_DESTINATION = "[download] Destination:"
# What remains after the last byte: merge, remux, checks.
DOWNLOAD_SHARE = 0.95
# Video then audio, downloaded one after the other: the video is by far the larger part.
_TWO_PART_WEIGHTS = (0.9, 0.1)


class YtDlpProgress:
  """Reads yt-dlp's lines and gives a fraction in [0, DOWNLOAD_SHARE] that NEVER goes back.

  As long as yt-dlp prints no percentage (a range cut by ffmpeg, for instance) the value stays
  unknown (None). One reader per attempt: a new attempt starts from nothing."""

  def __init__(self) -> None:
    self.value: Optional[float] = None
    self._parts = 1
    self._part = -1

  def feed(self, line: str) -> Optional[float]:
    """The new value when this line moved it forward, else None."""
    formats = _FORMATS_LINE.search(line)
    if formats:
      self._parts, self._part = formats.group(1).count("+") + 1, -1
      return None
    if line.startswith(_DESTINATION):
      self._part += 1
      return None
    percent = _PERCENT_LINE.match(line)
    if not percent:
      return None
    weights = _TWO_PART_WEIGHTS if self._parts == 2 else (1 / self._parts,) * self._parts
    part = min(max(self._part, 0), self._parts - 1)
    done = sum(weights[:part]) + weights[part] * min(float(percent.group(1)), 100.0) / 100
    value = round(DOWNLOAD_SHARE * done, 3)
    if self.value is not None and value <= self.value:
      return None
    self.value = value
    return value
