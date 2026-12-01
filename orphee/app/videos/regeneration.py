"""Regenerating a video whose file is gone, and what the Library shows of it.

A FAMILY is one video as its owner sees it: the original and every regeneration of it. The Library
shows one line per family, dated like the original, and removing it removes the whole family.
Nothing is stored for this: it is read from `previous_job_id` / `previous_render_id`.

A render's `previous_render_id` is also set by "retry" (`/montage/renders/{id}/retry`), which may
make a second video on purpose. It is a regeneration only with the SAME saved scene, when the file
of the video it starts from was already gone at that moment (or when it retries a failed attempt)."""
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from .. import job_store, montage_store, pg, task_cancel, task_queue
from ..http_errors import api_error
from .constants import KIND_DOWNLOAD, KIND_RENDER, REGENERATION_IN_PROGRESS, VIDEO_REPLACED

TABLES = {KIND_RENDER: "orphee_montage_renders", KIND_DOWNLOAD: "orphee_jobs"}
ACTIVE_STATUSES = {
  KIND_RENDER: (montage_store.QUEUED, montage_store.PREPARING, montage_store.RENDERING),
  KIND_DOWNLOAD: job_store.ACTIVE_STATUSES,
}
_TASK_ENTITIES = {KIND_RENDER: "montage_render", KIND_DOWNLOAD: "video_job"}

# `c` is a regeneration of (or a new attempt after) `p`.
_RENDER_LINK = (
  "c.previous_render_id = p.id AND c.scene_id = p.scene_id "
  "AND (p.status <> 'done' OR (p.file_state <> 'available' AND coalesce(p.file_deleted_at, p.finished_at) <= c.created_at))")
_JOB_LINK = "c.previous_job_id = p.id"       # only a regeneration sets it


def _family_cte(name: str, table: str, link: str) -> str:
  """Every row of the accounts asked for (%(user)s, NULL = all), whatever its status, with its
  family: `origin_*` are the dates of the first finished video of the line, `removed_above` the
  latest removal from the Library among those it descends from."""
  return f"""
  {name} AS (
    SELECT c.id, c.id AS family_id,
      CASE WHEN c.status = 'done' THEN c.created_at END AS origin_created_at,
      CASE WHEN c.status = 'done' THEN c.finished_at END AS origin_finished_at,
      NULL::timestamptz AS removed_above
    FROM {table} c
    WHERE (%(user)s::uuid IS NULL OR c.user_id = %(user)s::uuid)
      AND NOT EXISTS (SELECT 1 FROM {table} p WHERE {link})
    UNION ALL
    SELECT c.id, f.family_id,
      coalesce(f.origin_created_at, CASE WHEN c.status = 'done' THEN c.created_at END),
      coalesce(f.origin_finished_at, CASE WHEN c.status = 'done' THEN c.finished_at END),
      greatest(f.removed_above, p.removed_at)
    FROM {name} f JOIN {table} p ON p.id = f.id JOIN {table} c ON {link}
  )"""


FAMILY_CTES = ("WITH RECURSIVE" + _family_cte("render_family", TABLES[KIND_RENDER], _RENDER_LINK)
               + "," + _family_cte("job_family", TABLES[KIND_DOWNLOAD], _JOB_LINK))
_FAMILY_NAMES = {KIND_RENDER: "render_family", KIND_DOWNLOAD: "job_family"}


def in_library(row: str, family: str) -> str:
  """In the Library: finished, not removed, and not made while the video it replaces was being
  removed (a regeneration that finishes after the removal stays out)."""
  return (f"{row}.status = 'done' AND {row}.removed_at IS NULL "
          f"AND ({family}.removed_above IS NULL OR {family}.removed_above <= {row}.created_at)")


def current_order(row: str) -> str:
  """Which member of a family is its line: one with its file, a pinned one, then the latest."""
  return f"({row}.file_state = 'available') DESC, ({row}.pinned_at IS NOT NULL) DESC, {row}.created_at DESC, {row}.id"


async def family(kind: str, video_id: str, user_id: str) -> list[dict]:
  """Every row of the family of `video_id`, oldest first; `in_library` and `is_current` (the line
  shown) are computed. Empty if the account has no such row."""
  table, name = TABLES[kind], _FAMILY_NAMES[kind]
  rows = await pg.fetch_all(
    f"""{FAMILY_CTES}
    SELECT t.id::text AS id, t.status, t.file_state, t.removed_at, t.created_at,
      ({in_library("t", "f")}) AS in_library
    FROM {name} f JOIN {table} t ON t.id = f.id
    WHERE f.family_id = (SELECT family_id FROM {name} WHERE id = %(id)s::uuid)
    ORDER BY {current_order("t")}""",
    {"user": user_id, "id": video_id})
  current = next((r["id"] for r in rows if r["in_library"]), None)
  for row in rows:
    row["is_current"] = row["id"] == current
  return sorted(rows, key=lambda r: r["created_at"])


def replaced_error(current_id: str):
  return api_error(409, VIDEO_REPLACED, "Cette vidéo a déjà été régénérée.",
                   action="Utilise la nouvelle vidéo.", regenerated_id=current_id)


def _in_progress_error(regeneration_id: Optional[str]):
  return api_error(409, REGENERATION_IN_PROGRESS, "Une régénération de cette vidéo est déjà en cours.",
                   action="Attends qu'elle se termine, ou annule-la.", regeneration_id=regeneration_id)


@asynccontextmanager
async def exclusive(kind: str, video_id: str, user_id: str) -> AsyncIterator[None]:
  """Around the creation of a regeneration started from `video_id` (a finished video whose file is
  gone, or a failed attempt to remake one): one at a time per video, across processes.

  The lock is held while the new row is created, which can take seconds (the platform is asked
  about a download first): a second request is refused at once instead of waiting.
  409 REGENERATION_IN_PROGRESS, or VIDEO_REPLACED if a newer video already replaced this one."""
  members = await family(kind, video_id, user_id)
  key = members[0]["id"] if members else video_id
  async with pg.transaction() as lock:
    cursor = await lock.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS taken", (f"regenerate:{key}",))
    if not (await cursor.fetchone())["taken"]:
      raise _in_progress_error(None)
    members = await family(kind, video_id, user_id)          # again, now that nobody else can add one
    active = [m for m in members if m["status"] in ACTIVE_STATUSES[kind]]
    if active:
      raise _in_progress_error(active[-1]["id"])
    current = next((m for m in members if m["is_current"]), None)
    start = next((m for m in members if m["id"] == str(video_id)), None)
    if current is not None and current["id"] != str(video_id) and (
        (start is not None and start["status"] == "done") or current["file_state"] == "available"):
      raise replaced_error(current["id"])
    yield


async def cancel_pending(kind: str, members: list[dict]) -> None:
  """Stops the regenerations of a family still queued or running."""
  for member in members:
    if member["status"] not in ACTIVE_STATUSES[kind]:
      continue
    task = await task_queue.get_latest_task_for_entity(_TASK_ENTITIES[kind], member["id"])
    if task is not None and task["status"] in ("queued", "leased", "running"):
      await task_cancel.cancel(str(task["id"]))


async def mark_removed(kind: str, ids: list[str]) -> None:
  """Out of the Library for good, in one statement. The rows stay (history and statistics)."""
  await pg.fetch_one(
    f"UPDATE {TABLES[kind]} SET removed_at = now(), pinned_at = NULL WHERE id = ANY(%s::uuid[]) AND removed_at IS NULL "
    "RETURNING id", (ids,))
