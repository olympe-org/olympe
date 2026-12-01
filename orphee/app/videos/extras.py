"""Lot 2 additions around the library: subtitles already prepared, and the filmstrip of a source."""
import asyncio
import json
import math
import os
from typing import Optional

from PIL import Image

from .. import config, pg

# ── Subtitles already prepared ───────────────────────────────────────────────

# For each moment of an analysis, the extracts already transcribed over its WHOLE default passage
# (first start to last end of its segments, to the millisecond: the key of the cache), and the
# languages they were translated into.
_PREPARED = """
  WITH passage AS (
    SELECT m.id, round(min((s ->> 'start')::numeric), 3) AS start_s, round(max((s ->> 'end')::numeric), 3) AS end_s
    FROM orphee_clipper_moments m, jsonb_array_elements(m.segments) s
    WHERE m.source_id = %s GROUP BY m.id
  )
  SELECT p.id AS moment_id, tl.language AS translated
  FROM passage p
  JOIN orphee_clipper_extract_transcripts t
    ON t.moment_id = p.id AND t.status = 'done' AND t.start_seconds = p.start_s AND t.end_seconds = p.end_s
  LEFT JOIN orphee_clipper_extract_translations tl ON tl.extract_transcript_id = t.id AND tl.status = 'done'
"""


def languages_by_moment(rows: list[dict], original: Optional[str]) -> dict[str, list[str]]:
  """The original language (when it is known) plus the translations, sorted."""
  found: dict[str, set] = {}
  for row in rows:
    languages = found.setdefault(str(row["moment_id"]), set())
    if original:
      languages.add(original)
    if row["translated"]:
      languages.add(row["translated"])
  return {moment: sorted(values) for moment, values in found.items()}


async def prepared_languages(source_id: str, original: Optional[str]) -> dict[str, list[str]]:
  return languages_by_moment(await pg.fetch_all(_PREPARED, (source_id,)), original)


# ── Filmstrip ────────────────────────────────────────────────────────────────

_locks: dict[str, asyncio.Lock] = {}


def frame_times(duration: float, frames: int) -> tuple[float, list[float]]:
  """(interval, times from the start of the file): at most `frames` pictures, never closer than 1 s."""
  count = max(1, min(frames, int(duration)))
  interval = duration / count
  return round(interval, 3), [round(i * interval, 3) for i in range(count)]


async def _frame(video: str, at: float, output: str) -> bool:
  process = await asyncio.create_subprocess_exec(
    "nice", "-n", "10", "ffmpeg", "-loglevel", "error", "-y", "-ss", f"{at:.3f}", "-i", video, "-frames:v", "1",
    "-vf", f"scale={config.FILMSTRIP_FRAME_WIDTH}:-2", output,
    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
  await process.wait()
  return process.returncode == 0 and os.path.isfile(output)


def paths_for(directory: str) -> tuple[str, str]:
  return os.path.join(directory, "filmstrip.jpg"), os.path.join(directory, "filmstrip.json")


def cached(directory: str) -> Optional[dict]:
  image, meta = paths_for(directory)
  if not (os.path.isfile(image) and os.path.isfile(meta)):
    return None
  with open(meta, encoding="utf-8") as handle:
    return json.load(handle)


async def build(source_id: str, video: str, directory: str, duration: float) -> dict:
  """One sheet of pictures taken from the local video (ffmpeg only, no paid call), cached."""
  async with _locks.setdefault(source_id, asyncio.Lock()):
    done = cached(directory)
    if done is not None:
      return done
    interval, times = frame_times(duration, config.FILMSTRIP_FRAMES)
    work = os.path.join(directory, "filmstrip_frames")
    os.makedirs(work, exist_ok=True)
    try:
      pictures = []
      for index, at in enumerate(times):
        output = os.path.join(work, f"{index:03d}.jpg")
        pictures.append(output if await _frame(video, at, output) else None)
      first = next((p for p in pictures if p), None)
      if first is None:
        raise RuntimeError("aucune image n'a pu être extraite")
      with Image.open(first) as sample:
        width, height = sample.size
      columns = min(10, len(times))
      rows = math.ceil(len(times) / columns)
      sheet = Image.new("RGB", (columns * width, rows * height), (0, 0, 0))
      for index, picture in enumerate(pictures):
        if picture:
          with Image.open(picture) as tile:
            sheet.paste(tile, ((index % columns) * width, (index // columns) * height))
      image, meta = paths_for(directory)
      sheet.save(image, "JPEG", quality=75)
      description = {"frame_width": width, "frame_height": height, "columns": columns, "rows": rows,
                     "interval_seconds": interval, "offsets": times}
      with open(meta, "w", encoding="utf-8") as handle:
        json.dump(description, handle)
      return description
    finally:
      for name in os.listdir(work):
        os.remove(os.path.join(work, name))
      os.rmdir(work)
