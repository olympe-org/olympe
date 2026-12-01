"""Cached files of analysed videos (720p proxy, audio, 360p)."""
import os
from typing import Optional
from ...pg import fetch_all, fetch_one
from .. import fsops, paths
from .common import PurgeItem, PurgeResult


async def touch_source(source_id: str) -> None:
  """Records a read (player, editor, transcription, preview): the proxy and audio are kept 48 h from now."""
  await fetch_one("UPDATE orphee_clipper_sources SET last_accessed_at = now() WHERE id = %s RETURNING id", (source_id,))


_NO_ACTIVE_TASK = """
  NOT EXISTS (
    SELECT 1 FROM orphee_tasks t
    WHERE t.status IN ('queued', 'leased', 'running')
      AND (t.related_entity_id = s.id
           OR t.related_entity_id IN (SELECT m.id FROM orphee_clipper_moments m WHERE m.source_id = s.id))
  )"""


async def find_expirable_sources(ttl_hours: float, source_id: Optional[str] = None, limit: Optional[int] = None) -> list[dict]:
  """Sources whose video files may be deleted: analysis over, no running task on them or their
  contents, last access older than `ttl_hours` (0 = no age condition). Least recently used first."""
  rows = await fetch_all(
    f"""
    SELECT s.id, s.user_id, coalesce(s.last_accessed_at, s.updated_at) AS last_access
    FROM orphee_clipper_sources s
    WHERE s.purged_at IS NULL
      AND s.status IN ('analyzed', 'failed', 'cancelled', 'expired')
      AND (%(source)s::uuid IS NULL OR s.id = %(source)s::uuid)
      AND coalesce(s.last_accessed_at, s.updated_at) < now() - make_interval(secs => %(ttl)s)
      AND {_NO_ACTIVE_TASK}
    ORDER BY last_access ASC
    LIMIT %(limit)s
    """,
    {"source": source_id, "ttl": ttl_hours * 3600, "limit": limit},
  )
  return rows


async def find_purged_with_files() -> list[dict]:
  """Sources marked as purged that still have video files on disk (interrupted deletion): the next pass
  deletes them."""
  root = paths.sources_root()
  if not os.path.isdir(root):
    return []
  names = [n for n in os.listdir(root) if _video_files(n)]
  if not names:
    return []
  return await fetch_all(
    f"SELECT s.id FROM orphee_clipper_sources s WHERE s.purged_at IS NOT NULL AND s.id::text = ANY(%s) AND {_NO_ACTIVE_TASK}",
    (names,),
  )


def _video_files(source_id: str) -> list[str]:
  """Everything in a source folder EXCEPT thumbnails, which cannot be rebuilt without a download."""
  directory = paths.source_dir(source_id)
  if not os.path.isdir(directory):
    return []
  return [os.path.join(directory, name) for name in sorted(os.listdir(directory)) if name != paths.THUMBNAILS_DIRNAME]


async def purge_source_files(rows: list[dict], reason: str, dry_run: bool = False) -> PurgeResult:
  result = PurgeResult(dry_run)
  for row in rows:
    source_id = str(row["id"])
    entries = _video_files(source_id)
    size = sum(fsops.path_size(p) for p in entries)
    result.items.append(PurgeItem("source_files", source_id, paths.source_dir(source_id), size, reason))
    if dry_run:
      continue
    try:
      for entry in entries:
        fsops.delete_path(entry, f"source {source_id} : {reason}")
    except OSError as e:
      result.items.pop()
      result.failures.append(f"source {source_id} : {e}")
      continue  # `purged_at` only if EVERYTHING was deleted; otherwise the next pass retries
    await mark_source_files_deleted(source_id, reason)
  return result


async def mark_source_files_deleted(source_id: str, reason: str) -> None:
  await fetch_one(
    """
    UPDATE orphee_clipper_sources
    SET purged_at = now(), purged_reason = %s, restore_requested_at = NULL,
        proxy_path = NULL, audio_path = NULL, lowres_path = NULL, raw_path = NULL
    WHERE id = %s RETURNING id
    """,
    (reason, source_id),
  )


async def mark_source_files_restored(source_id: str, proxy: str, audio: Optional[str]) -> None:
  await fetch_one(
    """
    UPDATE orphee_clipper_sources
    SET purged_at = NULL, purged_reason = NULL, restore_requested_at = NULL, last_accessed_at = now(),
        proxy_path = %s, audio_path = %s
    WHERE id = %s RETURNING id
    """,
    (proxy, audio, source_id),
  )


def source_files_state(row: dict) -> str:
  """ready: files present; expired: deleted but downloadable again; preparing: restore under way."""
  if row.get("purged_at") is None:
    return "ready"
  return "preparing" if row.get("restore_requested_at") is not None else "expired"


async def request_restore(source_id: str) -> bool:
  """Records the restore request. True for the ONLY caller that must queue the task."""
  row = await fetch_one(
    """
    UPDATE orphee_clipper_sources SET restore_requested_at = now()
    WHERE id = %s AND purged_at IS NOT NULL AND restore_requested_at IS NULL RETURNING id
    """,
    (source_id,),
  )
  return row is not None


async def clear_restore_request(source_id: str) -> None:
  await fetch_one("UPDATE orphee_clipper_sources SET restore_requested_at = NULL WHERE id = %s RETURNING id", (source_id,))
