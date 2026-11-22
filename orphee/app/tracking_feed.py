"""One user's tasks, every category together (download, analysis, render, preparing an expired
source): the data behind `GET /tracking/active` and `GET /tracking/stream` (routers/tracking.py).

One light query lists the items (kind, id, title, project, active?); each item's detailed state
(the tracking envelope) is then read by the loaders of `/tracking/{kind}/{id}`, never duplicated here."""
from datetime import datetime
from typing import Optional

from . import deeplinks, pg

ACTIVE_DOWNLOAD = "('pending', 'downloading', 'processing')"
ACTIVE_ANALYSIS = "('pending', 'downloading', 'analyzing')"
ACTIVE_RENDER = "('queued', 'preparing', 'rendering')"

# `active`: queued or running. `ref_at`: when it ended, for "finished less than N hours ago".
_ITEMS = f"""
  SELECT * FROM (
    SELECT 'download'::text AS kind, j.id, j.title, j.project_id, j.status IN {ACTIVE_DOWNLOAD} AS active,
           coalesce(j.finished_at, j.updated_at) AS ref_at, j.created_at
    FROM orphee_jobs j WHERE j.user_id = %(user)s
    UNION ALL
    SELECT 'analysis', s.id, s.title, s.project_id, s.status IN {ACTIVE_ANALYSIS},
           coalesce(s.finished_at, s.created_at), s.created_at
    FROM orphee_clipper_sources s WHERE s.user_id = %(user)s
    UNION ALL
    SELECT 'render', r.id, coalesce(r.title, b.title), r.project_id, r.status IN {ACTIVE_RENDER},
           coalesce(r.finished_at, r.updated_at), r.created_at
    FROM orphee_montage_renders r JOIN orphee_montage_batches b ON b.id = r.batch_id WHERE r.user_id = %(user)s
    UNION ALL
    SELECT 'source_files', s.id, s.title, s.project_id, true, s.restore_requested_at, s.restore_requested_at
    FROM orphee_clipper_sources s
    WHERE s.user_id = %(user)s AND s.purged_at IS NOT NULL AND s.restore_requested_at IS NOT NULL
  ) t
  WHERE t.active OR t.ref_at >= %(since)s
  ORDER BY t.active DESC, t.created_at DESC
  LIMIT %(limit)s
"""


async def list_items(user_id: str, since: datetime, limit: int) -> list[dict]:
  """Active items plus those finished since `since`, active ones first."""
  return await pg.fetch_all(_ITEMS, {"user": user_id, "since": since, "limit": limit})


def result_url(kind: str, item_id: str, project_id: Optional[str], status: str) -> Optional[str]:
  """Front link to the result of a SUCCESSFUL task (None otherwise, or when the front has no page for it):
  an analysis goes to the project's selection step; a video (download, render) to "My videos"."""
  if status != "done":
    return None
  if kind == "analysis":
    return deeplinks.studio_url(project_id, "selection") if project_id else None
  if kind in ("download", "render"):
    return deeplinks.video_url(item_id)
  return None
