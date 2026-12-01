"""Tracking additions: the ended tasks of the last days (GET /tracking/history), the title of the task
that goes before a waiting one, and the picture of a render that has none of its own yet."""
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from . import config, pg
from .media_tokens import MediaSigner

TIMEZONE = "Europe/Paris"

# The time a task took: from its first start to its end in the queue; null when it never started.
_DURATION = """(SELECT extract(epoch FROM t.finished_at - t.started_at)::float8 FROM orphee_tasks t
  WHERE t.related_entity_type = '{entity}' AND t.related_entity_id::text = {alias}.id::text
    AND t.started_at IS NOT NULL AND t.finished_at IS NOT NULL ORDER BY t.created_at DESC LIMIT 1)"""

_HISTORY = f"""
  SELECT j.id, 'download'::text AS kind, j.title, j.project_id,
    CASE WHEN j.status = 'done' THEN 'done' ELSE 'failed' END AS status,
    coalesce(j.finished_at, j.updated_at) AS finished_at, {_DURATION.format(entity='video_job', alias='j')} AS processing_seconds,
    j.thumbnail_url AS remote_thumbnail, NULL::uuid AS moment_id, false AS has_render_thumbnail,
    NULL::int AS moments, NULL::int AS clips, coalesce(j.quality, j.requested_quality) AS quality,
    j.duration_seconds::float8 AS seconds, j.width, j.height, NULL::boolean AS credit_consumed,
    j.removed_at IS NOT NULL AS removed
  FROM orphee_jobs j WHERE j.user_id = %(user)s AND j.status IN ('done', 'failed')
  UNION ALL
  SELECT s.id, 'analysis', s.title, s.project_id,
    CASE WHEN s.status = 'failed' THEN 'failed' ELSE 'done' END,
    coalesce(s.finished_at, s.updated_at), {_DURATION.format(entity='clipper_source', alias='s')},
    s.thumbnail_url, NULL::uuid, false,
    (SELECT count(*)::int FROM orphee_clipper_moments m
       WHERE m.source_id = s.id AND m.superseded_at IS NULL AND m.verify_status != 'verify_rejected'),
    (SELECT count(*)::int FROM orphee_montage_renders r JOIN orphee_clipper_moments m ON m.id = r.moment_id
       WHERE m.source_id = s.id AND r.status = 'done'),
    NULL, NULL, NULL, NULL, s.credit_consumed_at IS NOT NULL, false
  FROM orphee_clipper_sources s WHERE s.user_id = %(user)s AND s.status IN ('analyzed', 'expired', 'failed')
  UNION ALL
  SELECT r.id, 'render', coalesce(r.title, b.title), r.project_id,
    CASE WHEN r.status = 'done' THEN 'done' ELSE 'failed' END,
    coalesce(r.finished_at, r.updated_at), {_DURATION.format(entity='montage_render', alias='r')},
    NULL, r.moment_id, r.thumbnail_path IS NOT NULL, NULL, NULL, NULL, r.duration_seconds::float8, r.width, r.height, NULL,
    r.removed_at IS NOT NULL
  FROM orphee_montage_renders r JOIN orphee_montage_batches b ON b.id = r.batch_id
  WHERE r.user_id = %(user)s AND r.status IN ('done', 'failed')
"""


def period_start(period: str, now: datetime) -> datetime:
  """Never further than TRACKING_HISTORY_DAYS. `today`: since midnight in Paris; `week`: since Monday."""
  oldest = now - timedelta(days=config.TRACKING_HISTORY_DAYS)
  if period == "all":
    return oldest
  midnight = now.astimezone(ZoneInfo(TIMEZONE)).replace(hour=0, minute=0, second=0, microsecond=0)
  if period == "week":
    midnight -= timedelta(days=midnight.weekday())
  return max(oldest, midnight)


def shape_of(width: Optional[int], height: Optional[int]) -> Optional[str]:
  """"9:16" for 1080x1920; null when the size is unknown."""
  if not width or not height:
    return None
  from math import gcd
  divisor = gcd(width, height)
  return f"{width // divisor}:{height // divisor}"


def history_item(row: dict, signer: MediaSigner) -> dict:
  kind, done = row["kind"], row["status"] == "done"
  item_id = str(row["id"])
  if kind == "render":
    thumbnail = signer.render_thumbnail(item_id) if row["has_render_thumbnail"] else None
  else:
    thumbnail = row["remote_thumbnail"]
  result = None
  if done and kind == "analysis":
    result = {"moments": row["moments"], "clips": row["clips"]}
  elif done and kind == "download":
    result = {"files": 1, "quality": row["quality"], "video_seconds": row["seconds"],
              "width": row["width"], "height": row["height"]}
  elif done:
    result = {"montage_seconds": row["seconds"], "shape": shape_of(row["width"], row["height"])}
  return {
    "id": item_id, "kind": kind, "title": row["title"], "thumbnail_url": thumbnail, "status": row["status"],
    "result": result, "processing_seconds": row["processing_seconds"], "finished_at": row["finished_at"],
    # Only an analysis costs a credit, and only when it succeeds: a failed one that never consumed it
    # kept the account whole (true). Null for the kinds that cost nothing.
    "credits_refunded": (not row["credit_consumed"]) if kind == "analysis" and not done else None,
    "project_id": str(row["project_id"]) if row["project_id"] else None,
    "video_id": item_id if done and kind in ("download", "render") and not row.get("removed") else None,
  }


async def history(user_id: str, period: str, limit: int, offset: int, now: datetime, signer: MediaSigner) -> dict:
  params = {"user": user_id, "since": period_start(period, now), "limit": limit, "offset": offset}
  base = f"SELECT * FROM ({_HISTORY}) h WHERE h.finished_at >= %(since)s"
  rows = await pg.fetch_all(f"{base} ORDER BY h.finished_at DESC, h.id LIMIT %(limit)s OFFSET %(offset)s", params)
  total = await pg.fetch_one(f"SELECT count(*)::int AS n FROM ({base}) c", params)
  return {"total": total["n"], "items": [history_item(r, signer) for r in rows]}


# ── The task before a waiting one ────────────────────────────────────────────

# The queue is shared by every account: only a task of the SAME account is ever named.
_PREVIOUS_TITLE = """
  WITH me AS (SELECT * FROM orphee_tasks WHERE id = %(task)s)
  SELECT coalesce(j.title, s.title, r.title, b.title) AS title
  FROM orphee_tasks t JOIN me ON t.queue_name = me.queue_name AND t.user_id = me.user_id AND t.id <> me.id
  LEFT JOIN orphee_jobs j ON t.related_entity_type = 'video_job' AND j.id::text = t.related_entity_id::text
  LEFT JOIN orphee_clipper_sources s ON t.related_entity_type = 'clipper_source' AND s.id::text = t.related_entity_id::text
  LEFT JOIN orphee_montage_renders r ON t.related_entity_type = 'montage_render' AND r.id::text = t.related_entity_id::text
  LEFT JOIN orphee_montage_batches b ON b.id = r.batch_id
  WHERE t.status IN ('leased', 'running')
     OR (t.status = 'queued' AND (t.priority > me.priority OR (t.priority = me.priority AND t.created_at < me.created_at)))
  ORDER BY (t.status = 'queued') DESC, t.priority ASC, t.created_at DESC
  LIMIT 1
"""


async def previous_title(task_id: str) -> Optional[str]:
  row = await pg.fetch_one(_PREVIOUS_TITLE, {"task": task_id})
  return row["title"] if row else None


# ── The picture of a render without one yet ──────────────────────────────────

async def source_thumbnail(render_id: str, signer: Optional[MediaSigner]) -> Optional[str]:
  """The picture of the FIRST extract's source: the clipper moment's, else the source video's as kept
  by the analysis or by one of the account's projects. Null when none was ever recorded."""
  row = await pg.fetch_one(
    "SELECT r.user_id, s.scene -> 'timeline' -> 0 -> 'source' AS source FROM orphee_montage_renders r "
    "JOIN orphee_montage_scenes s ON s.id = r.scene_id WHERE r.id = %s", (render_id,))
  source = (row or {}).get("source") or {}
  if source.get("type") == "moment":
    moment = await pg.fetch_one(
      "SELECT m.id, m.thumbnail_path, s.thumbnail_url FROM orphee_clipper_moments m "
      "JOIN orphee_clipper_sources s ON s.id = m.source_id WHERE m.id::text = %s AND s.user_id = %s",
      (source.get("moment_id"), row["user_id"]))
    if moment is None:
      return None
    if moment["thumbnail_path"] and signer is not None:
      return signer.moment_thumbnail(str(moment["id"]))
    return moment["thumbnail_url"]
  if source.get("url"):
    known = await pg.fetch_one(
      "SELECT ps.thumbnail_url FROM orphee_project_sources ps JOIN orphee_projects p ON p.id = ps.project_id "
      "WHERE p.user_id = %s AND ps.url = %s AND ps.thumbnail_url IS NOT NULL ORDER BY ps.created_at DESC LIMIT 1",
      (row["user_id"], source["url"]))
    return known["thumbnail_url"] if known else None
  return None
