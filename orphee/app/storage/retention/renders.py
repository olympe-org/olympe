"""Final files of clips and montages."""
from typing import Optional
from ...pg import fetch_all, fetch_one
from .. import fsops, paths
from .common import DOWNLOAD_PROTECTION_MINUTES, PurgeItem, PurgeResult


async def find_expired_renders(ttl_days: float, user_id: Optional[str] = None, only_before_age_hours: float = 0.0,
                               limit: Optional[int] = None, include_pinned: bool = False) -> list[dict]:
  """Renders whose file is still there and older than `ttl_days` (0 = no age condition), never newer than
  `only_before_age_hours`, never being read by the user right now. Closest to expiry first.

  A PINNED video never expires and is spared by the disk pressure: it is excluded, unless `include_pinned` (an
  explicit admin purge of an account, and the per-account quota, which evicts the oldest pinned or not)."""
  return await fetch_all(
    """
    SELECT id, user_id, finished_at, file_size_bytes, title, pinned_at IS NOT NULL AS pinned
    FROM orphee_montage_renders r
    WHERE r.status = 'done' AND r.file_state = 'available'
      AND (%(pinned)s OR r.pinned_at IS NULL)
      AND (%(user)s::uuid IS NULL OR r.user_id = %(user)s::uuid)
      AND r.finished_at < now() - make_interval(secs => %(ttl)s)
      AND r.finished_at < now() - make_interval(secs => %(min_age)s)
      AND (r.last_downloaded_at IS NULL OR r.last_downloaded_at < now() - make_interval(mins => %(protect)s))
    ORDER BY r.finished_at ASC
    LIMIT %(limit)s
    """,
    {"user": user_id, "ttl": ttl_days * 86400, "min_age": only_before_age_hours * 3600,
     "protect": DOWNLOAD_PROTECTION_MINUTES, "limit": limit, "pinned": include_pinned},
  )


async def purge_render_files(rows: list[dict], reason: str, state: str = "expired", dry_run: bool = False) -> PurgeResult:
  """Deletes a render's video file; its tiny thumbnail stays to illustrate the history.

  `state`: expired (retention, emergency, admin), evicted (quota) or deleted (by the user)."""
  result = PurgeResult(dry_run)
  for row in rows:
    render_id = str(row["id"])
    video = paths.render_final_path(render_id)
    size = fsops.path_size(video)
    result.items.append(PurgeItem("render", render_id, video, size, reason))
    if dry_run:
      continue
    try:
      fsops.delete_path(video, f"rendu {render_id} ({state}) : {reason}")
    except OSError as e:
      result.items.pop()
      result.failures.append(f"rendu {render_id} : {e}")
      continue
    await mark_render_file_deleted(render_id, state, reason)
  return result


async def mark_render_file_deleted(render_id: str, state: str, reason: str) -> None:
  await fetch_one(
    """
    UPDATE orphee_montage_renders
    SET file_state = %s, file_deleted_at = now(), file_deleted_reason = %s, output_path = NULL, pinned_at = NULL
    WHERE id = %s RETURNING id
    """,
    (state, reason, render_id),
  )


async def touch_render_download(render_id: str) -> None:
  await fetch_one("UPDATE orphee_montage_renders SET last_downloaded_at = now() WHERE id = %s RETURNING id", (render_id,))


async def find_renders_to_notify(ttl_days: float, notice_days: float) -> list[dict]:
  """Renders expiring within `notice_days` and not announced yet."""
  return await fetch_all(
    """
    SELECT r.id, r.user_id, r.title, r.finished_at, r.finished_at + make_interval(secs => %(ttl)s) AS expires_at
    FROM orphee_montage_renders r
    WHERE r.status = 'done' AND r.file_state = 'available' AND r.expiry_notice_sent_at IS NULL AND r.pinned_at IS NULL
      AND r.finished_at + make_interval(secs => %(ttl)s) < now() + make_interval(secs => %(notice)s)
    ORDER BY r.user_id, r.finished_at
    """,
    {"ttl": ttl_days * 86400, "notice": notice_days * 86400},
  )


async def claim_expiry_notice(render_id: str) -> bool:
  """True only once per render (the first caller wins)."""
  row = await fetch_one(
    "UPDATE orphee_montage_renders SET expiry_notice_sent_at = now() WHERE id = %s AND expiry_notice_sent_at IS NULL RETURNING id",
    (render_id,),
  )
  return row is not None
