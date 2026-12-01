"""PostgreSQL access for projects, their sources and their selections.

Only SQL lives here; the rules (limits, invalidation, confirmation) are in service.py.
Functions that take `conn` run inside the caller's transaction."""
from typing import Optional

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .. import pg

_PROJECT_COLUMNS = {"type", "step", "furthest_step", "status", "title", "states", "scene", "archived_at"}
_SOURCE_COLUMNS = {
  "url", "platform", "title", "channel_name", "duration_seconds", "thumbnail_url", "position",
  "analysis_start_seconds", "analysis_end_seconds", "analysis_source_id", "analysis_stale", "url_history", "removed_at",
}
_NEW_SOURCE_COLUMNS = {
  "url", "platform", "title", "channel_name", "duration_seconds", "thumbnail_url",
  "analysis_start_seconds", "analysis_end_seconds", "analysis_source_id",
}
_SELECTION_COLUMNS = {"segments", "scene", "label", "position", "moment_id", "discarded_at", "discarded_reason"}
_JSON_COLUMNS = {"url_history", "segments", "scene", "states"}

SORTABLE = {"updated_at": "p.updated_at", "created_at": "p.created_at", "title": "lower(coalesce(p.title, ''))"}


# ── Helpers ──────────────────────────────────────────────────────────────────

async def _one(conn: psycopg.AsyncConnection, query, params: tuple | dict = ()) -> Optional[dict]:
  cursor = await conn.execute(query, params)
  row = await cursor.fetchone() if cursor.description else None
  return dict(row) if row else None


async def _all(conn: psycopg.AsyncConnection, query, params: tuple | dict = ()) -> list[dict]:
  cursor = await conn.execute(query, params)
  return [dict(r) for r in await cursor.fetchall()]


def _assignments(fields: dict, allowed: set[str]) -> tuple[sql.Composed, list]:
  """`col = %s, ...` for the given fields (JSON columns wrapped), refusing unknown columns."""
  unknown = set(fields) - allowed
  if unknown:
    raise ValueError(f"Colonnes non modifiables : {sorted(unknown)}")
  clause = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(column)) for column in fields)
  values = [Jsonb(v) if column in _JSON_COLUMNS and v is not None else v for column, v in fields.items()]
  return clause, values


async def _count(query: str, params: tuple) -> int:
  return (await pg.fetch_one(query, params))["n"]


async def _next_position(conn: psycopg.AsyncConnection, table: str, project_id: str) -> int:
  """The next position in a project's list. The project row is locked first so that two
  concurrent inserts never get the same number."""
  await _one(conn, "SELECT id FROM orphee_projects WHERE id = %s FOR UPDATE", (project_id,))
  row = await _one(conn, f"SELECT coalesce(max(position), -1) + 1 AS p FROM {table} WHERE project_id = %s", (project_id,))
  return row["p"]


# ── Projects ─────────────────────────────────────────────────────────────────

async def count_open_projects(user_id: str) -> int:
  """Non-archived projects: the ones that count against the per-user limit."""
  return await _count("SELECT count(*)::int AS n FROM orphee_projects WHERE user_id = %s AND status <> 'archived'", (user_id,))


async def create_project(user_id: str, type_: str, title: Optional[str], states: dict, scene: Optional[dict]) -> dict:
  return await pg.fetch_one(
    "INSERT INTO orphee_projects (user_id, type, title, states, scene) VALUES (%s, %s, %s, %s, %s) RETURNING *",
    (user_id, type_, title, Jsonb(states), Jsonb(scene) if scene is not None else None),
  )


async def get_project(project_id: str) -> Optional[dict]:
  return await pg.fetch_one("SELECT * FROM orphee_projects WHERE id = %s", (project_id,))


async def lock_project(conn: psycopg.AsyncConnection, project_id: str) -> Optional[dict]:
  """The project, locked until the transaction ends: two simultaneous saves apply one
  after the other instead of mixing."""
  return await _one(conn, "SELECT * FROM orphee_projects WHERE id = %s FOR UPDATE", (project_id,))


async def write_project(conn: psycopg.AsyncConnection, project_id: str, values: dict) -> dict:
  """Write the given columns and bump `revision` (one write = one revision)."""
  clause, params = _assignments(values, _PROJECT_COLUMNS)
  return await _one(
    conn,
    sql.SQL("UPDATE orphee_projects SET {}, revision = revision + 1 WHERE id = %s RETURNING *").format(clause),
    (*params, project_id),
  )


async def touch_project(project_id: str, conn: Optional[psycopg.AsyncConnection] = None) -> None:
  """Bump `updated_at` so the project climbs back to the top of "recent" without changing its
  `revision` (which only counts `PATCH /projects/{id}` saves)."""
  query = "UPDATE orphee_projects SET updated_at = now() WHERE id = %s"
  if conn is not None:
    await conn.execute(query, (project_id,))
  else:
    await pg.fetch_one(query + " RETURNING id", (project_id,))


def _list_filters(user_id: str, filters: dict) -> tuple[str, dict]:
  clauses, params = ["p.user_id = %(user)s"], {"user": user_id}

  status = filters.get("status")
  clauses.append("p.status = %(status)s" if status else "p.status <> 'archived'")
  if status:
    params["status"] = status

  for key in ("type", "step"):
    if filters.get(key):
      clauses.append(f"p.{key} = %({key})s")
      params[key] = filters[key]

  for column, key, op in (("created_at", "created_after", ">="), ("created_at", "created_before", "<"),
                          ("updated_at", "updated_after", ">="), ("updated_at", "updated_before", "<")):
    if filters.get(key) is not None:
      clauses.append(f"p.{column} {op} %({key})s")
      params[key] = filters[key]

  if not filters.get("include_empty", True):
    clauses.append("EXISTS (SELECT 1 FROM orphee_project_sources es WHERE es.project_id = p.id AND es.removed_at IS NULL)")

  if filters.get("q"):
    clauses.append("p.title ILIKE %(q)s")
    params["q"] = pg.contains_pattern(filters["q"])
  return " AND ".join(clauses), params


# A list row: counts plus what the card shows (first source, and the best AI moment's thumbnail).
_SUMMARY_SELECT = """
  SELECT p.id, p.user_id, p.type, p.step, p.furthest_step, p.status, p.title, p.revision, p.created_at, p.updated_at, p.archived_at,
    (SELECT count(*)::int FROM orphee_project_sources s WHERE s.project_id = p.id AND s.removed_at IS NULL) AS sources_count,
    (SELECT count(*)::int FROM orphee_project_selections x WHERE x.project_id = p.id AND x.discarded_at IS NULL) AS selections_count,
    (SELECT count(*)::int FROM orphee_clipper_moments m JOIN orphee_project_sources s ON s.analysis_source_id = m.source_id
       WHERE s.project_id = p.id AND s.removed_at IS NULL AND m.superseded_at IS NULL
         AND m.verify_status != 'verify_rejected') AS moments_count,
    (SELECT count(*)::int FROM orphee_montage_renders r WHERE r.project_id = p.id AND r.status = 'done') AS clips_count,
    fs.title AS source_title, fs.platform AS source_platform, fs.thumbnail_url AS source_thumbnail_url, fs.top_moment_id
  FROM orphee_projects p
  LEFT JOIN LATERAL (
    SELECT s.title, s.platform, s.thumbnail_url,
      (SELECT m.id FROM orphee_clipper_moments m
        WHERE m.source_id = s.analysis_source_id AND m.superseded_at IS NULL AND m.thumbnail_path IS NOT NULL
        ORDER BY m.score DESC NULLS LAST LIMIT 1) AS top_moment_id
    FROM orphee_project_sources s WHERE s.project_id = p.id AND s.removed_at IS NULL
    ORDER BY s.position, s.created_at LIMIT 1
  ) fs ON true
"""


async def list_projects(user_id: str, filters: dict, order: str, limit: int, offset: int) -> tuple[list[dict], int]:
  """Summaries (no states, no scenes) and the total count.

  `order` is a key of SORTABLE, with a `-` prefix for descending (`-updated_at` is the default)."""
  column = SORTABLE.get(order.lstrip("-"))
  if column is None:
    raise ValueError(f"Tri inconnu : {order!r}")
  direction = "DESC" if order.startswith("-") else "ASC"
  where, params = _list_filters(user_id, filters)

  rows = await pg.fetch_all(
    f"{_SUMMARY_SELECT} WHERE {where} ORDER BY {column} {direction}, p.id LIMIT %(limit)s OFFSET %(offset)s",
    {**params, "limit": limit, "offset": offset},
  )
  total = await _count(f"SELECT count(*)::int AS n FROM orphee_projects p WHERE {where}", params)
  return rows, total


# ── Sources ──────────────────────────────────────────────────────────────────

async def list_sources(project_id: str, include_removed: bool = False) -> list[dict]:
  removed = "" if include_removed else " AND removed_at IS NULL"
  return await pg.fetch_all(
    f"SELECT * FROM orphee_project_sources WHERE project_id = %s{removed} ORDER BY position, created_at", (project_id,))


async def get_source(project_id: str, source_id: str) -> Optional[dict]:
  return await pg.fetch_one(
    "SELECT * FROM orphee_project_sources WHERE id = %s AND project_id = %s", (source_id, project_id))


async def count_active_sources(project_id: str) -> int:
  return await _count(
    "SELECT count(*)::int AS n FROM orphee_project_sources WHERE project_id = %s AND removed_at IS NULL", (project_id,))


async def find_source_by_url(project_id: str, url: str) -> Optional[dict]:
  return await pg.fetch_one(
    "SELECT * FROM orphee_project_sources WHERE project_id = %s AND url = %s AND removed_at IS NULL", (project_id, url))


async def add_source(project_id: str, fields: dict) -> dict:
  unknown = set(fields) - _NEW_SOURCE_COLUMNS
  if unknown:
    raise ValueError(f"Colonnes inconnues : {sorted(unknown)}")
  names = sql.SQL(", ").join(sql.Identifier(c) for c in fields)
  marks = sql.SQL(", ").join(sql.Placeholder() for _ in fields)

  async with pg.transaction() as conn:
    position = await _next_position(conn, "orphee_project_sources", project_id)
    return await _one(
      conn,
      sql.SQL("INSERT INTO orphee_project_sources (project_id, position, {}) VALUES (%s, %s, {}) RETURNING *").format(names, marks),
      (project_id, position, *fields.values()),
    )


async def update_source(conn: psycopg.AsyncConnection, source_id: str, fields: dict) -> dict:
  clause, params = _assignments(fields, _SOURCE_COLUMNS)
  return await _one(
    conn, sql.SQL("UPDATE orphee_project_sources SET {} WHERE id = %s RETURNING *").format(clause), (*params, source_id))


async def set_analysis(project_id: str, source_id: str, analysis_source_id: str,
                       start: Optional[float], end: Optional[float]) -> None:
  """A new analysis becomes the source's current one, so it is no longer "to redo"."""
  await pg.fetch_one(
    "UPDATE orphee_project_sources SET analysis_source_id = %s, analysis_stale = false, "
    "analysis_start_seconds = %s, analysis_end_seconds = %s WHERE id = %s AND project_id = %s RETURNING id",
    (analysis_source_id, start, end, source_id, project_id),
  )


# ── Selections ───────────────────────────────────────────────────────────────

# A selection joined with its AI moment (if any):
#   moment_has_thumbnail - the moment has a thumbnail served by the server;
#   moment_segments      - the bounds the AI proposed (never modified), for the "AI proposal" button.
_SELECTION_SELECT = """
  SELECT x.*, (m.thumbnail_path IS NOT NULL) AS moment_has_thumbnail, m.segments AS moment_segments
  FROM orphee_project_selections x LEFT JOIN orphee_clipper_moments m ON m.id = x.moment_id
"""


async def list_selections(project_id: str, include_discarded: bool = False) -> list[dict]:
  discarded = "" if include_discarded else " AND x.discarded_at IS NULL"
  return await pg.fetch_all(
    f"{_SELECTION_SELECT} WHERE x.project_id = %s{discarded} ORDER BY x.position, x.created_at", (project_id,))


async def get_selection(project_id: str, selection_id: str) -> Optional[dict]:
  return await pg.fetch_one(f"{_SELECTION_SELECT} WHERE x.id = %s AND x.project_id = %s", (selection_id, project_id))


async def count_source_selections(source_id: str) -> dict:
  """A source's active selections: `{"total", "with_scene"}` (how many already have a montage)."""
  return await pg.fetch_one(
    "SELECT count(*)::int AS total, count(scene)::int AS with_scene FROM orphee_project_selections "
    "WHERE project_source_id = %s AND discarded_at IS NULL", (source_id,))


async def count_active_selections(project_id: str) -> int:
  return await _count(
    "SELECT count(*)::int AS n FROM orphee_project_selections WHERE project_id = %s AND discarded_at IS NULL", (project_id,))


async def add_selection(project_id: str, source_id: str, kind: str, moment_id: Optional[str], label: Optional[str],
                        segments: list[dict], scene: Optional[dict]) -> dict:
  async with pg.transaction() as conn:
    position = await _next_position(conn, "orphee_project_selections", project_id)
    return await _one(
      conn,
      "INSERT INTO orphee_project_selections (project_id, project_source_id, kind, moment_id, position, label, segments, scene) "
      "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
      (project_id, source_id, kind, moment_id, position, label, Jsonb(segments), Jsonb(scene) if scene is not None else None),
    )


async def update_selection(selection_id: str, fields: dict) -> dict:
  clause, params = _assignments(fields, _SELECTION_COLUMNS)
  return await pg.fetch_one(
    sql.SQL("UPDATE orphee_project_selections SET {} WHERE id = %s RETURNING *").format(clause), (*params, selection_id))


async def discard_source_selections(conn: psycopg.AsyncConnection, source_id: str, reason: str) -> int:
  """Set aside (mark, never delete) a source's still-active selections; returns how many."""
  rows = await _all(
    conn,
    "UPDATE orphee_project_selections SET discarded_at = now(), discarded_reason = %s "
    "WHERE project_source_id = %s AND discarded_at IS NULL RETURNING id",
    (reason, source_id),
  )
  return len(rows)


# ── Tasks and videos attached to the project ─────────────────────────────────

async def list_linked(project_id: str) -> dict[str, list[dict]]:
  """The analyses, plain downloads, batches and renders launched from the project."""
  async with pg.transaction() as conn:
    return {
      "analyses": await _all(
        conn, "SELECT id, url, title, status, created_at, updated_at FROM orphee_clipper_sources "
              "WHERE project_id = %s ORDER BY created_at DESC", (project_id,)),
      "downloads": await _all(
        conn, "SELECT id, title, status, file_state, created_at, updated_at FROM orphee_jobs "
              "WHERE project_id = %s ORDER BY created_at DESC", (project_id,)),
      "batches": await _all(
        conn, "SELECT id, title, source_id, created_at FROM orphee_montage_batches "
              "WHERE project_id = %s ORDER BY created_at DESC", (project_id,)),
      "renders": await _all(
        conn, "SELECT id, batch_id, title, status, file_state, created_at, updated_at FROM orphee_montage_renders "
              "WHERE project_id = %s ORDER BY created_at DESC", (project_id,)),
    }
