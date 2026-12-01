"""Unified "My videos": one query for renders (`kind` = render) and plain downloads
(`kind` = download), plus pinning (migration 80).

Nothing is ever deleted: a file's state is a column (`file_state`) and the row stays."""
from typing import Optional

from .. import pg
from ..storage import retention
from ..storage.settings import Policy
from . import regeneration
from .constants import KIND_DOWNLOAD, KIND_RENDER, STATUS_TO_FILE_STATE

SORTABLE = {
  "created_at": "v.created_at",
  "finished_at": "v.sort_finished_at",
  "title": "lower(coalesce(v.title, ''))",
  "duration": "v.duration_seconds",
  "size": "v.file_size_bytes",
  "expires_at": "v.expires_at",
}

# Both tables brought to the same shape. A render has its thumbnail on the server and its publication
# texts; a download has the remote thumbnail URL noted at launch. `family_id` and the `origin_*` dates
# come from videos/regeneration.py.
_UNION = f"""
  SELECT r.id, '{KIND_RENDER}'::text AS kind, r.user_id, r.title, r.duration_seconds::float8 AS duration_seconds,
    r.width, r.height, r.file_size_bytes, r.file_state, r.file_deleted_at, r.finished_at, r.created_at, r.pinned_at,
    r.project_id, r.language, r.description, r.hashtags, r.credits, r.moment_id, r.batch_id, r.created_at AS made_at,
    (r.thumbnail_path IS NOT NULL) AS has_thumbnail, NULL::text AS remote_thumbnail_url,
    fam.family_id, fam.origin_created_at, fam.origin_finished_at,
    NULL::text AS quality, NULL::text AS requested_quality,
    CASE WHEN r.moment_id IS NOT NULL THEN 'clip' ELSE 'montage' END AS origin,
    CASE WHEN r.moment_id IS NULL THEN
      CASE WHEN sc.scene -> 'components' @> '[{{"type": "ranked_list"}}]' THEN 'ranking' ELSE 'compilation' END END AS montage_type,
    coalesce(cs.title, first.title) AS source_title,
    coalesce(cs.channel_name, first.channel_name, r.credits -> 0 ->> 'channel') AS source_channel,
    coalesce(r.credits -> 0 ->> 'url', cs.url, sc.scene -> 'timeline' -> 0 -> 'source' ->> 'url') AS source_url
  FROM orphee_montage_renders r
  JOIN render_family fam ON fam.id = r.id
  LEFT JOIN orphee_montage_scenes sc ON sc.id = r.scene_id
  LEFT JOIN orphee_clipper_moments mo ON mo.id = r.moment_id
  LEFT JOIN orphee_clipper_sources cs ON cs.id = mo.source_id
  -- A montage from links: what one of the account's projects kept about the first link.
  LEFT JOIN LATERAL (
    SELECT ps.title, ps.channel_name FROM orphee_project_sources ps JOIN orphee_projects p ON p.id = ps.project_id
    WHERE p.user_id = r.user_id AND ps.url = sc.scene -> 'timeline' -> 0 -> 'source' ->> 'url'
    ORDER BY ps.created_at DESC LIMIT 1) first ON true
  WHERE {regeneration.in_library("r", "fam")}
  UNION ALL
  SELECT j.id, '{KIND_DOWNLOAD}'::text, j.user_id, j.title, j.duration_seconds::float8,
    j.width, j.height, j.file_size_bytes, j.file_state, j.file_deleted_at, j.finished_at, j.created_at, j.pinned_at,
    j.project_id, NULL::text, NULL::text, '{{}}'::text[], '[]'::jsonb, NULL::uuid, NULL::uuid, j.created_at,
    j.local_thumbnail, j.thumbnail_url,
    fam.family_id, fam.origin_created_at, fam.origin_finished_at,
    j.quality, j.requested_quality,
    'download', NULL::text, j.source_title, j.source_channel, j.source_url
  FROM orphee_jobs j
  JOIN job_family fam ON fam.id = j.id
  WHERE {regeneration.in_library("j", "fam")}
"""

# The line each family shows (`current_id`). A replaced video keeps answering by its identifier.
_FAMILIES = f"""
  SELECT u.*, first_value(u.id) OVER (PARTITION BY u.kind, u.family_id ORDER BY {regeneration.current_order("u")}) AS current_id
  FROM ({_UNION}) u
"""


def _pending(kind: str) -> str:
  """The family's regeneration still queued or running, started after this video."""
  table, name = regeneration.TABLES[kind], f"{'render' if kind == KIND_RENDER else 'job'}_family"
  statuses = ", ".join(f"'{s}'" for s in regeneration.ACTIVE_STATUSES[kind])
  return (f"(SELECT n.id FROM {name} nf JOIN {table} n ON n.id = nf.id WHERE nf.family_id = w.family_id "
          f"AND n.status IN ({statuses}) AND n.created_at > w.made_at ORDER BY n.created_at DESC LIMIT 1)")


_PENDING_RENDER, _PENDING_DOWNLOAD = _pending(KIND_RENDER), _pending(KIND_DOWNLOAD)

# `expires_at` is when the CURRENT retention ends (the admin can change it, so it is never stored);
# NULL for a pinned video or one whose file is gone. The active share link, if any, rides along.
# `created_at` is the original's, so a regeneration keeps its place; `finished_at` stays this file's
# (it dates the expiry), and `sort_finished_at` the original's. `regenerated_id` is the video that
# replaced this one, else its regeneration under way: never a failed or cancelled one.
_SELECT = f"""{regeneration.FAMILY_CTES}
  SELECT v.*,
    CASE WHEN v.file_state = 'available' AND v.pinned_at IS NULL AND v.finished_at IS NOT NULL
         THEN CASE WHEN v.kind = '{KIND_DOWNLOAD}' THEN {retention.download_expiry_sql("v")}
                   ELSE v.finished_at + make_interval(secs => %(ttl)s) END END AS expires_at,
    s.duration AS share_duration, s.expires_at AS share_expires_at, s.token AS share_token, s.created_at AS share_created_at
  FROM (
    SELECT w.id, w.kind, w.user_id, w.title, w.duration_seconds, w.width, w.height, w.file_size_bytes, w.file_state,
      w.file_deleted_at, w.finished_at, coalesce(w.origin_created_at, w.created_at) AS created_at, w.pinned_at,
      w.project_id, w.language, w.description, w.hashtags, w.credits, w.moment_id, w.batch_id, w.has_thumbnail,
      w.remote_thumbnail_url, w.quality, w.requested_quality, w.origin, w.montage_type, w.source_title,
      w.source_channel, w.source_url, w.current_id, coalesce(w.origin_finished_at, w.finished_at) AS sort_finished_at,
      CASE WHEN w.current_id <> w.id THEN w.current_id
           WHEN w.kind = '{KIND_RENDER}' THEN {_PENDING_RENDER}
           ELSE {_PENDING_DOWNLOAD} END AS regenerated_id
    FROM ({_FAMILIES}) w
  ) v
  LEFT JOIN orphee_video_shares s ON s.video_id = v.id AND s.revoked_at IS NULL
    AND (s.expires_at IS NULL OR s.expires_at > now())
"""

SECONDS_PER_DAY = 86400


def _expiry_params(policy: Policy) -> dict:
  return {"ttl": policy.render_ttl_days * SECONDS_PER_DAY, **retention.download_expiry_params(policy.downloads)}


# An ACTIVE link: neither revoked nor expired (the join), on a file still there (else the link only
# answers "unavailable", and its announced end is past).
_SHARED = "(v.share_token IS NOT NULL AND v.file_state = 'available')"
_PINNED = "v.pinned_at IS NOT NULL"
# The counters of the Library's tabs: name -> condition.
_COUNTERS = {
  "all": "true", "clip": "v.origin = 'clip'", "montage": "v.origin = 'montage'", "download": "v.origin = 'download'",
  "pinned": _PINNED, "shared": _SHARED,
}


def _period(filters: dict) -> tuple[list[str], dict]:
  clauses, params = [], {}
  for key, op in (("created_after", ">="), ("created_before", "<")):
    if filters.get(key) is not None:
      clauses.append(f"v.created_at {op} %({key})s")
      params[key] = filters[key]
  return clauses, params


def _where(filters: dict) -> tuple[str, dict]:
  clauses, params = ["true"], {}

  if filters.get("origin"):
    clauses.append("v.origin = %(origin)s")
    params["origin"] = filters["origin"]
  if filters.get("shared") is not None:
    clauses.append(_SHARED if filters["shared"] else f"NOT {_SHARED}")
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

  period, period_params = _period(filters)
  clauses += period
  params.update(period_params)

  if filters.get("q"):
    clauses.append("v.title ILIKE %(q)s")
    params["q"] = pg.contains_pattern(filters["q"])
  return " AND ".join(clauses), params


async def list_videos(user_id: Optional[str], filters: dict, sort: str, descending: bool, limit: int, offset: int,
                      policy: Policy) -> tuple[list[dict], int]:
  """(page, total). `user_id` None means every account (admin); `sort` is a key of SORTABLE."""
  column = SORTABLE.get(sort)
  if column is None:
    raise ValueError(f"Tri inconnu : {sort!r}")
  direction = "DESC" if descending else "ASC"
  where, params = _where(filters)
  base = {"user": user_id, **_expiry_params(policy), **params}

  where = f"v.id = v.current_id AND {where}"                 # one line per family
  rows = await pg.fetch_all(
    f"SELECT * FROM ({_SELECT}) v WHERE {where} ORDER BY {column} {direction} NULLS LAST, v.id LIMIT %(limit)s OFFSET %(offset)s",
    {**base, "limit": limit, "offset": offset},
  )
  total = await pg.fetch_one(f"SELECT count(*)::int AS n FROM ({_SELECT}) v WHERE {where}", base)
  return rows, total["n"]


async def library_counts(user_id: str, filters: dict, policy: Policy) -> dict:
  """How many videos each tab holds, over the WHOLE library of the account. Only the period of
  `filters` applies: the other filters and the page never change these numbers."""
  period, params = _period(filters)
  columns = ", ".join(f'count(*) FILTER (WHERE {condition})::int AS "{name}"' for name, condition in _COUNTERS.items())
  where = " AND ".join(["v.id = v.current_id", *period])
  return await pg.fetch_one(f"SELECT {columns} FROM ({_SELECT}) v WHERE {where}",
                            {"user": user_id, **_expiry_params(policy), **params})


async def get_video(video_id: str, policy: Policy) -> Optional[dict]:
  """A finished video of either type (render and download UUIDs never overlap), replaced ones included."""
  owner = await pg.fetch_one(                       # only the owner's families are then read
    "SELECT user_id FROM orphee_jobs WHERE id = %(id)s::uuid "
    "UNION ALL SELECT user_id FROM orphee_montage_renders WHERE id = %(id)s::uuid", {"id": video_id})
  if owner is None:
    return None
  rows = await pg.fetch_all(f"SELECT * FROM ({_SELECT}) v WHERE v.id = %(id)s::uuid",
                            {"user": owner["user_id"], **_expiry_params(policy), "id": video_id})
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
