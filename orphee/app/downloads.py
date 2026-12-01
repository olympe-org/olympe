"""Plain downloads: the qualities offered, the quality obtained, and the progress read from yt-dlp's
output. Pure functions (no database, no network)."""
import re
from typing import Optional

QUALITY_1080P, QUALITY_720P, QUALITY_AUDIO = "1080p", "720p", "audio"
QUALITIES = (QUALITY_1080P, QUALITY_720P, QUALITY_AUDIO)
DEFAULT_QUALITY = QUALITY_1080P
MEDIA_VIDEO, MEDIA_AUDIO = "video", "audio"
DOWNLOAD_LIMIT_REACHED = "DOWNLOAD_LIMIT_REACHED"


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
