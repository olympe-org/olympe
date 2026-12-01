"""JSON views of a download for the live tracking."""
from typing import Optional
from . import task_queue
from .job_store import ACTIVE_STATUSES, db_get_job, live_state, retry_waiting


async def current_job(job_id: str) -> Optional[dict]:
  """State of a download job. A separate worker runs it, so it is read from the database; until it ends,
  the live status and message come from the task (job_store.live_state)."""
  db_row = await db_get_job(job_id)
  if db_row is None:
    return None
  job = {**db_row, "job_id": str(db_row["id"]), "user_id": str(db_row["user_id"])}
  task_row = await task_queue.get_latest_task_for_entity("video_job", job_id)
  job["status"], message = live_state(db_row["status"], task_row)
  if message:
    job["message"] = message
  # A waiting task has no progress: what an earlier attempt reached is not kept.
  waiting = (task_row or {}).get("status") == "queued"
  job["progress"] = None if waiting else ((task_row or {}).get("progress") or {}).get("progress")
  if db_row["status"] in ACTIVE_STATUSES:
    job["retry"] = retry_waiting(task_row)
  return job


def job_view(job: dict) -> dict:
  view = {
    "job_id":     job["job_id"],
    "status":     job["status"],
    "title":      job["title"],
    "created_at": job["created_at"],
    "updated_at": job["updated_at"],
    "error":      job["error"],
    "project_id": str(job["project_id"]) if job.get("project_id") else None,
    "thumbnail_url": job.get("thumbnail_url"),    # the platform's picture of the source
    "requested_quality": job.get("requested_quality"),
    "quality": job.get("quality"),
    "width": job.get("width"),                   # the video's displayed size; null before it exists, and for audio
    "height": job.get("height"),
  }
  if job.get("retry"):
    view["retry"] = job["retry"]
  if job.get("message") is not None:
    view["message"] = job["message"]
  return view
