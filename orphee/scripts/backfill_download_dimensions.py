#!/usr/bin/env python3
"""Measures the downloads made before their size was recorded (migration 93), from the file still on
the server. No call to any platform. It only fills EMPTY fields, and can be run again.

    docker exec olympe-orphee python3 scripts/backfill_download_dimensions.py              # simulation
    docker exec olympe-orphee python3 scripts/backfill_download_dimensions.py --apply
    ... --exclude-user NAME      # leaves that account alone (repeatable)

- a video gets `width` and `height` (as displayed: rotation applied), and `quality` if it is missing;
- an MP3 gets no size; `quality` becomes "audio" if it is missing;
- a download without its file, or with an unreadable one, stays as it is.

Writing a row also moves its `updated_at` (database trigger). Nothing else changes."""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from app import downloads, pg  # noqa: E402
from app.services import ffmpeg  # noqa: E402
from app.storage import paths  # noqa: E402

_CANDIDATES = """
  SELECT j.id::text AS id, j.user_id::text AS user_id, u.username, j.quality, j.requested_quality, j.width, j.height
  FROM orphee_jobs j JOIN orphee_users u ON u.id = j.user_id
  WHERE j.status = 'done' AND j.file_state = 'available' AND NOT u.username = ANY(%(excluded)s::text[])
    AND (j.quality IS NULL
         OR ((j.width IS NULL OR j.height IS NULL) AND j.quality <> 'audio'))
  ORDER BY j.created_at
"""
# Each column keeps what it already holds.
_FILL = ("UPDATE orphee_jobs SET width = coalesce(width, %(width)s), height = coalesce(height, %(height)s), "
         "quality = coalesce(quality, %(quality)s) WHERE id = %(id)s")


async def _measure(row: dict) -> dict | None:
  """What can be added to this row, from its file; None when there is nothing to read."""
  video = paths.job_output_path(row["user_id"], row["id"], False)
  audio = paths.job_output_path(row["user_id"], row["id"], True)
  if os.path.isfile(audio) and not os.path.isfile(video):
    return {"width": None, "height": None, "quality": downloads.QUALITY_AUDIO}
  if not os.path.isfile(video):
    return None
  width, height = await ffmpeg.probe_dimensions(video)
  if not width:
    return None
  return {"width": width, "height": height, "quality": downloads.obtained_quality(width, height)}


async def backfill(apply: bool, excluded: list[str], log=print) -> dict:
  rows = await pg.fetch_all(_CANDIDATES, {"excluded": excluded})
  counts = {"candidates": len(rows), "filled": 0, "without_file": 0}
  for row in rows:
    found = await _measure(row)
    added = {key: value for key, value in (found or {}).items() if value is not None and row[key] is None}
    if not added:
      counts["without_file"] += 1
      log(f"  {row['id']} ({row['username']}) : rien à lire, laissé tel quel")
      continue
    counts["filled"] += 1
    log(f"  {row['id']} ({row['username']}) : " + ", ".join(f"{k}={v}" for k, v in added.items()))
    if apply:
      async with pg.transaction() as conn:
        await conn.execute(_FILL, {"id": row["id"], "width": None, "height": None, "quality": None, **added})
  return counts


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
  parser.add_argument("--apply", action="store_true", help="writes (without it: simulation only)")
  parser.add_argument("--exclude-user", action="append", default=[], help="account left untouched")
  options = parser.parse_args()
  counts = asyncio.run(backfill(options.apply, options.exclude_user))
  verb = "complétés" if options.apply else "à compléter (SIMULATION : rien n'est écrit)"
  print(f"{counts['candidates']} téléchargements incomplets avec fichier annoncé : {counts['filled']} {verb}, "
        f"{counts['without_file']} laissés tels quels.")


if __name__ == "__main__":
  main()
