"""Unified "My videos": one query for renders (`kind` = render) and plain downloads
(`kind` = download), plus pinning (migration 80).

Nothing is ever deleted: a file's state is a column (`file_state`) and the row stays."""
from typing import Optional

from .. import pg
from .constants import KIND_DOWNLOAD, KIND_RENDER, STATUS_TO_FILE_STATE

SORTABLE = {
  "created_at": "v.created_at",
  "finished_at": "v.finished_at",
  "title": "lower(coalesce(v.title, ''))",
  "duration": "v.duration_seconds",
  "size": "v.file_size_bytes",
  "expires_at": "v.expires_at",
}

# Both tables brought to the same shape. A render has its thumbnail on the server and its publication
# texts; a download has the remote thumbnail URL noted at launch. `regenerated_id` is the latest relaunch.
_UNION = f"""
  SELECT r.id, '{KIND_RENDER}'::text AS kind, r.user_id, r.title, r.duration_seconds::float8 AS duration_seconds,
    r.width, r.height, r.file_size_bytes, r.file_state, r.file_deleted_at, r.finished_at, r.created_at, r.pinned_at,
    r.project_id, r.language, r.description, r.hashtags, r.credits, r.moment_id, r.batch_id,
    (r.thumbnail_path IS NOT NULL) AS has_thumbnail, NULL::text AS remote_thumbnail_url,
    (SELECT n.id FROM orphee_montage_renders n WHERE n.previous_render_id = r.id ORDER BY n.created_at DESC LIMIT 1) AS regenerated_id
  FROM orphee_montage_renders r
  WHERE r.status = 'done' AND (%(user)s::uuid IS NULL OR r.user_id = %(user)s::uuid)
  UNION ALL
  SELECT j.id, '{KIND_DOWNLOAD}'::text, j.user_id, j.title, j.duration_seconds::float8,
    NULL::int, NULL::int, j.file_size_bytes, j.file_state, j.file_deleted_at, j.finished_at, j.created_at, j.pinned_at,
    j.project_id, NULL::text, NULL::text, '{{}}'::text[], '[]'::jsonb, NULL::uuid, NULL::uuid,
    false, j.thumbnail_url,
    (SELECT n.id FROM orphee_jobs n WHERE n.previous_job_id = j.id ORDER BY n.created_at DESC LIMIT 1)
  FROM orphee_jobs j
  WHERE j.status = 'done' AND (%(user)s::uuid IS NULL OR j.user_id = %(user)s::uuid)
"""

# `expires_at` is when the CURRENT retention ends (the admin can change it, so it is never stored);
# NULL for a pinned video or one whose file is gone. The active share link, if any, rides along.
_SELECT = f"""
  SELECT v.*,
    CASE WHEN v.file_state = 'available' AND v.pinned_at IS NULL AND v.finished_at IS NOT NULL
         THEN v.finished_at + make_interval(secs => %(ttl)s) END AS expires_at,
    s.duration AS share_duration, s.expires_at AS share_expires_at, s.token AS share_token, s.created_at AS share_created_at
  FROM ({_UNION}) v
  LEFT JOIN orphee_video_shares s ON s.video_id = v.id AND s.revoked_at IS NULL
    AND (s.expires_at IS NULL OR s.expires_at > now())
"""

SECONDS_PER_DAY = 86400


def _where(filters: dict) -> tuple[str, dict]:
  clauses, params = ["true"], {}

  if filters.get("kind"):
    clauses.append("v.kind = %(kind)s")
    params["kind"] = filters["kind"]
  if filters.get("status"):
    clauses.append("v.file_state = %(file_state)s")
    params["file_state"] = STATUS_TO_FILE_STATE[filters["status"]]
  if filters.get("pinned") is not None:
    clauses.append("(v.pinned_at IS NOT NULL) = %(pinned)s")
    params["pinned"] = filters["pinned"]
  if filters.get("project_id"):
    clauses.append("v.project_id = %(project_id)s::uuid")
    params["project_id"] = filters["project_id"]

  for key, op in (("created_after", ">="), ("created_before", "<")):
    if filters.get(key) is not None:
      clauses.append(f"v.created_at {op} %({key})s")
      params[key] = filters[key]

  if filters.get("q"):
    clauses.append("v.title ILIKE %(q)s")
    params["q"] = pg.contains_pattern(filters["q"])
  return " AND ".join(clauses), params


async def list_videos(user_id: Optional[str], filters: dict, sort: str, descending: bool, limit: int, offset: int,
                      ttl_days: float) -> tuple[list[dict], int]:
  """(page, total). `user_id` None means every account (admin); `sort` is a key of SORTABLE."""
  column = SORTABLE.get(sort)
  if column is None:
    raise ValueError(f"Tri inconnu : {sort!r}")
  direction = "DESC" if descending else "ASC"
  where, params = _where(filters)
  base = {"user": user_id, "ttl": ttl_days * SECONDS_PER_DAY, **params}

  rows = await pg.fetch_all(
    f"SELECT * FROM ({_SELECT}) v WHERE {where} ORDER BY {column} {direction} NULLS LAST, v.id LIMIT %(limit)s OFFSET %(offset)s",
    {**base, "limit": limit, "offset": offset},
  )
  total = await pg.fetch_one(f"SELECT count(*)::int AS n FROM ({_SELECT}) v WHERE {where}", base)
  return rows, total["n"]


async def get_video(video_id: str, ttl_days: float) -> Optional[dict]:
  """A ready video of either type (render and download UUIDs never overlap)."""
  rows = await pg.fetch_all(
    f"SELECT * FROM ({_SELECT}) v WHERE v.id = %(id)s::uuid", {"user": None, "ttl": ttl_days * SECONDS_PER_DAY, "id": video_id})
  return rows[0] if rows else None


# ── Pinning ──────────────────────────────────────────────────────────────────

class PinLimitReached(Exception):
  def __init__(self, limit: int, used: int):
    super().__init__(f"{used}/{limit} vidéos épinglées")
    self.limit, self.used = limit, used


_TABLES = {KIND_RENDER: "orphee_montage_renders", KIND_DOWNLOAD: "orphee_jobs"}

# Pinned videos whose file is still there: only those count against the limit.
_PINNED_COUNT = """
  SELECT ((SELECT count(*) FROM orphee_montage_renders WHERE user_id = %(u)s AND pinned_at IS NOT NULL AND file_state = 'available')
        + (SELECT count(*) FROM orphee_jobs WHERE user_id = %(u)s AND pinned_at IS NOT NULL AND file_state = 'available'))::int AS n
"""


async def count_pinned(user_id: str) -> int:
  return (await pg.fetch_one(_PINNED_COUNT, {"u": user_id}))["n"]


async def set_pinned(user_id: str, kind: str, video_id: str, pinned: bool, max_pinned: int) -> bool:
  """Pin or unpin (idempotent); True if the state changed.

  Pinning raises PinLimitReached beyond `max_pinned`. Counting and writing happen under a per-user
  lock, so two simultaneous pins can never exceed the limit."""
  table = _TABLES[kind]
  async with pg.transaction() as conn:
    if not pinned:
      cursor = await conn.execute(
        f"UPDATE {table} SET pinned_at = NULL WHERE id = %s AND user_id = %s AND pinned_at IS NOT NULL RETURNING id",
        (video_id, user_id))
      return await cursor.fetchone() is not None

    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"pin:{user_id}",))
    cursor = await conn.execute(f"SELECT pinned_at FROM {table} WHERE id = %s AND user_id = %s", (video_id, user_id))
    row = await cursor.fetchone()
    if row is None or row["pinned_at"] is not None:
      return False

    cursor = await conn.execute(_PINNED_COUNT, {"u": user_id})
    used = (await cursor.fetchone())["n"]
    if used >= max_pinned:
      raise PinLimitReached(max_pinned, used)

    await conn.execute(f"UPDATE {table} SET pinned_at = now() WHERE id = %s AND user_id = %s", (video_id, user_id))
    return True
