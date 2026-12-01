"""Files of plain downloads, which have their own retention period."""
import os
from typing import Optional
from ...pg import fetch_all, fetch_one
from .. import fsops, paths
from ..settings import DownloadRetention
from .common import DOWNLOAD_PROTECTION_MINUTES, PurgeItem, PurgeResult


def download_expiry_sql(alias: str) -> str:
  """When a download's file expires: DownloadRetention.expires_at, in SQL. Parameters:
  download_expiry_params()."""
  return (f"({alias}.finished_at + make_interval(secs => CASE WHEN {alias}.finished_at < %(dl_since)s::timestamptz "
          f"THEN %(dl_previous)s::float8 ELSE %(dl_ttl)s::float8 END))")


def download_expiry_params(rule: Optional[DownloadRetention]) -> dict:
  if rule is None:
    return {"dl_ttl": 0.0, "dl_since": None, "dl_previous": 0.0}
  return {"dl_ttl": rule.ttl_days * 86400, "dl_since": rule.since, "dl_previous": rule.previous_ttl_days * 86400}


async def find_expired_jobs(rule: Optional[DownloadRetention], user_id: Optional[str] = None,
                            only_before_age_hours: float = 0.0, limit: Optional[int] = None,
                            include_pinned: bool = False) -> list[dict]:
  """Downloads whose deadline under `rule` has passed (None = no deadline condition: quota, disk
  pressure, account purge)."""
  return await fetch_all(
    f"""
    SELECT id, user_id, finished_at, file_size_bytes, title, pinned_at IS NOT NULL AS pinned
    FROM orphee_jobs j
    WHERE j.status = 'done' AND j.file_state = 'available' AND j.finished_at IS NOT NULL
      AND (%(pinned)s OR j.pinned_at IS NULL)
      AND (%(user)s::uuid IS NULL OR j.user_id = %(user)s::uuid)
      AND (%(any_age)s OR {download_expiry_sql("j")} < now())
      AND j.finished_at < now() - make_interval(secs => %(min_age)s)
      AND (j.last_downloaded_at IS NULL OR j.last_downloaded_at < now() - make_interval(mins => %(protect)s))
    ORDER BY j.finished_at ASC
    LIMIT %(limit)s
    """,
    {"user": user_id, "any_age": rule is None, "min_age": only_before_age_hours * 3600,
     "protect": DOWNLOAD_PROTECTION_MINUTES, "limit": limit, "pinned": include_pinned,
     **download_expiry_params(rule)},
  )


async def purge_job_files(rows: list[dict], reason: str, state: str = "expired", dry_run: bool = False) -> PurgeResult:
  """Deletes a download's final file; the row (title, URL, passage) stays so it can be regenerated."""
  result = PurgeResult(dry_run)
  for row in rows:
    job_id = str(row["id"])
    video = paths.job_final_path(row["user_id"], job_id)
    size = fsops.path_size(video)
    result.items.append(PurgeItem("job", job_id, video, size, reason))
    if dry_run:
      continue
    try:
      fsops.delete_path(video, f"téléchargement {job_id} ({state}) : {reason}")
      try:
        os.rmdir(os.path.dirname(video))  # the job folder, if empty
      except OSError:
        pass
    except OSError as e:
      result.items.pop()
      result.failures.append(f"téléchargement {job_id} : {e}")
      continue
    await mark_job_file_deleted(job_id, state, reason)
  return result


async def mark_job_file_deleted(job_id: str, state: str, reason: str) -> None:
  await fetch_one(
    "UPDATE orphee_jobs SET file_state = %s, file_deleted_at = now(), file_deleted_reason = %s, pinned_at = NULL "
    "WHERE id = %s RETURNING id",
    (state, reason, job_id),
  )


async def touch_job_download(job_id: str) -> None:
  await fetch_one("UPDATE orphee_jobs SET last_downloaded_at = now() WHERE id = %s RETURNING id", (job_id,))
