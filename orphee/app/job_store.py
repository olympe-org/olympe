import asyncio
import contextvars
import uuid
from datetime import datetime, timezone
from typing import Optional

import psycopg
from psycopg.rows import dict_row

from .config import DATABASE_URL, DOWNLOAD_MAX_FULL_SECONDS
from .storage import fsops, paths

# Progress of a job run by a worker, reported to orphee_tasks.progress (rate limited) without
# changing the signature of any caller of update_job. The task handler sets it; a ContextVar is
# isolated per asyncio task, so concurrent tasks never mix their progress. None outside the queue.
_current_progress_reporter: "contextvars.ContextVar" = contextvars.ContextVar(
  "_current_progress_reporter", default=None,
)

PENDING     = "pending"
DOWNLOADING = "downloading"
PROCESSING  = "processing"
DONE        = "done"
FAILED      = "failed"
CANCELLED   = "cancelled"

# There is NO in-memory copy of a download's state: the API creates the job, a WORKER (another
# process) runs it and only writes to the database. A copy kept here would stay "pending" for ever.
# The database is the only source (db_get_job, db_get_active_jobs_for_user).

# Running processes: job_id -> list. A list because several yt-dlp or ffmpeg processes run under
# one job_id, and all must be killable when the task is cancelled.
_processes: dict[str, list[asyncio.subprocess.Process]] = {}

def final_path(user_id: str, job_id: str) -> str:
  return paths.job_final_path(user_id, job_id)


def cleanup_job_artifacts(user_id: str, job_id: str) -> None:
  """Removes raw/, clips/ and overlays/ and keeps final.mp4."""
  for sub in ("raw", "clips", "overlays"):
    fsops.delete_quietly(paths.job_subdir(user_id, job_id, sub), "job terminé : fichiers intermédiaires")


def create_job(user_id: str, title: Optional[str]) -> dict:
  """A new job's identifier and folders. Its row is written by db_insert_job."""
  job_id = str(uuid.uuid4())
  now = datetime.now(timezone.utc).isoformat()
  for sub in ("raw", "clips"):
    fsops.ensure_dir(paths.job_subdir(user_id, job_id, sub))
  return {"job_id": job_id, "user_id": user_id, "status": PENDING, "title": title,
          "created_at": now, "updated_at": now, "error": None}


def set_progress_reporter(reporter) -> None:
  """Set by the task handler before running the pipeline: a task_queue.ProgressReporter, or None."""
  _current_progress_reporter.set(reporter)


# What THIS process (the worker running the task) last said about a job: the progress fraction, and
# the status/message. Every progress write carries them all: a write of one never erases the others.
_fractions: dict[str, float] = {}
_said: dict[str, dict] = {}


def set_fraction(job_id: str, fraction: Optional[float]) -> None:
  """`None`: the job is over, forget everything about it."""
  if fraction is None:
    _fractions.pop(job_id, None)
    _said.pop(job_id, None)
  else:
    _fractions[job_id] = max(fraction, _fractions.get(job_id, 0.0))


def update_job(job_id: str, **kwargs) -> None:
  """Reflects a step of the work to orphee_tasks.progress, when a ProgressReporter is set (the
  worker's download handler). Nothing else is written: the job's state lives in the database."""
  reporter = _current_progress_reporter.get()
  if reporter is None:
    return
  said = _said.setdefault(job_id, {"status": None, "message": None})
  said.update({key: kwargs[key] for key in ("status", "message") if key in kwargs})
  payload = dict(said)
  if job_id in _fractions:
    payload["progress"] = _fractions[job_id]
  reporter.report_soon(payload)


ACTIVE_STATUSES = (PENDING, DOWNLOADING, PROCESSING)


def retry_waiting(task: Optional[dict]) -> Optional[dict]:
  """`{attempt, max_attempts}` of the NEXT attempt while a task waits for it after a failure that
  may pass (or after its worker disappeared); else None."""
  if not task or task.get("status") != "queued" or task.get("error_kind") != "transient" or not task.get("attempt"):
    return None
  return {"attempt": task["attempt"] + 1, "max_attempts": task["max_attempts"]}


def retry_message(retry: dict) -> str:
  return f"Petit souci, nouvel essai automatique ({retry['attempt']} sur {retry['max_attempts']})"


def live_state(db_status: str, task: Optional[dict]) -> tuple[str, Optional[str]]:
  """(status, message) to show for a download. The database wins once the job has ended; while it
  has not, a task a worker is running says where it is (`orphee_jobs.status` stays 'pending')."""
  if db_status in ACTIVE_STATUSES:
    retry = retry_waiting(task)
    if retry:
      return PENDING, retry_message(retry)
  if db_status not in ACTIVE_STATUSES or not task or task.get("status") not in ("leased", "running"):
    return db_status, None
  progress = task.get("progress") or {}
  # A NEW attempt is shown as soon as it runs: after the wait announced for it, plain "waiting"
  # again until the first percentage would look like a step back.
  again = task.get("status") == "running" and task.get("error_kind") == "transient"
  if not progress and not again:
    return db_status, None                # taken by a worker, nothing started yet
  said = progress.get("status")
  # An end announced by the worker counts only once the database has it (the file is served from it).
  return (said if said in (DOWNLOADING, PROCESSING) else DOWNLOADING), progress.get("message")


async def db_get_active_jobs_for_user(user_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT j.id, j.title, j.status, j.created_at, j.updated_at, t.status AS task_status, t.progress,
               t.attempt, t.max_attempts, t.error_kind
        FROM orphee_jobs j
        LEFT JOIN LATERAL (
          SELECT status, progress, attempt, max_attempts, error_kind FROM orphee_tasks
          WHERE related_entity_type = 'video_job' AND related_entity_id::text = j.id::text
          ORDER BY created_at DESC LIMIT 1) t ON true
        WHERE j.user_id = %s AND j.status = ANY(%s)
        ORDER BY j.created_at
        """,
        (user_id, list(ACTIVE_STATUSES)),
      )
      rows = await cur.fetchall()
  jobs = []
  for row in rows:
    status, message = live_state(row["status"], {**row, "status": row["task_status"]})
    jobs.append({"job_id": str(row["id"]), "title": row["title"], "status": status, "message": message,
                 "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat()})
  return jobs


def register_process(job_id: str, process: asyncio.subprocess.Process) -> None:
  _processes.setdefault(job_id, []).append(process)

def unregister_process(job_id: str, process: Optional[asyncio.subprocess.Process] = None) -> None:
  """Unregisters one process, since several may share a job_id. Without `process`, unregisters all."""
  if process is None:
    _processes.pop(job_id, None)
    return
  remaining = [p for p in _processes.get(job_id, []) if p is not process]
  if remaining:
    _processes[job_id] = remaining
  else:
    _processes.pop(job_id, None)

def get_processes(job_id: str) -> list[asyncio.subprocess.Process]:
  return list(_processes.get(job_id, []))


# ── Database helpers used by background tasks ─────────────────────────────────

async def db_insert_job(job_id: str, user_id: str, title: str, source_url: Optional[str] = None,
                        start_time: Optional[str] = None, duration: Optional[int] = None,
                        previous_job_id: Optional[str] = None, project_id: Optional[str] = None,
                        thumbnail_url: Optional[str] = None, requested_quality: Optional[str] = None,
                        max_active: Optional[int] = None, source_title: Optional[str] = None,
                        source_channel: Optional[str] = None, counted_seconds: Optional[int] = None,
                        max_total_seconds: Optional[int] = None) -> None:
  """`source_url`, `start_time` and `duration`: what was asked, kept so the download can be
  regenerated after its file expired.
  `project_id`: the project it starts from; `thumbnail_url`: the platform's thumbnail.
  `max_active` and `max_total_seconds`: limits on the account's downloads queued or running, in
  number (DownloadLimitReached) and in total duration (DownloadDurationReached)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    if max_active is not None:
      # Count and insert under one per-account lock: simultaneous requests never exceed the limit.
      await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"downloads:{user_id}",))
      # A row older than migration 94 has no counted duration: its passage, else the longest video.
      cursor = await conn.execute(
        "SELECT count(*) AS n, coalesce(sum(coalesce(dl_counted_seconds, dl_duration, %s)), 0) AS seconds "
        "FROM orphee_jobs WHERE user_id = %s AND status IN ('pending', 'downloading', 'processing')",
        (DOWNLOAD_MAX_FULL_SECONDS, user_id),
      )
      row = await cursor.fetchone()
      if row["n"] >= max_active:
        raise DownloadLimitReached(max_active, row["n"])
      if max_total_seconds is not None and row["seconds"] + counted_seconds > max_total_seconds:
        raise DownloadDurationReached(max_total_seconds, int(row["seconds"]), counted_seconds)
    await conn.execute(
      "INSERT INTO orphee_jobs (id, user_id, title, status, source_url, dl_start_time, dl_duration, previous_job_id, "
      "project_id, thumbnail_url, requested_quality, source_title, source_channel, dl_counted_seconds) "
      "VALUES (%s, %s, %s, 'pending', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
      (job_id, user_id, title, source_url, start_time, duration, previous_job_id, project_id, thumbnail_url,
       requested_quality, source_title, source_channel, counted_seconds),
    )


class DownloadLimitReached(Exception):
  def __init__(self, limit: int, active: int):
    super().__init__(f"{active}/{limit} active downloads")
    self.limit, self.active = limit, active


class DownloadDurationReached(Exception):
  def __init__(self, limit: int, active: int, requested: int):
    super().__init__(f"{active}+{requested}/{limit} seconds")
    self.limit, self.active, self.requested = limit, active, requested


async def db_set_local_thumbnail(job_id: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_jobs SET local_thumbnail = true WHERE id = %s", (job_id,))


async def db_set_job_picture(job_id: str, quality: Optional[str], width: Optional[int], height: Optional[int]) -> None:
  """What the file produced really is. No size for an MP3."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_jobs SET quality = %s, width = %s, height = %s WHERE id = %s",
                       (quality, width, height, job_id))

async def db_update_job_status(job_id: str, status: str, error: Optional[str] = None, file_size_bytes: Optional[int] = None, duration_seconds: Optional[int] = None) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_jobs SET status = %s, error = %s, file_size_bytes = %s, duration_seconds = %s, "
      "finished_at = CASE WHEN %s = 'done' THEN now() ELSE finished_at END WHERE id = %s",
      (status, error, file_size_bytes, duration_seconds, status, job_id),
    )

async def db_get_job(job_id: str) -> Optional[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_jobs WHERE id = %s", (job_id,))
      row = await cur.fetchone()
  return dict(row) if row else None

async def db_delete_job(job_id: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_jobs WHERE id = %s", (job_id,))


async def db_recover_interrupted_jobs() -> int:
  """Marks FAILED the jobs left under way with no queue task to finish them. Called once at startup;
  returns how many."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_jobs SET status = 'failed',
          error = 'Le traitement a été interrompu, relance-le.'
        WHERE status IN ('pending', 'downloading', 'processing')
          -- a download waiting in (or run by) the queue survives an API restart: the worker owns it
          AND NOT EXISTS (
            SELECT 1 FROM orphee_tasks t
            WHERE t.related_entity_type = 'video_job' AND t.related_entity_id::text = orphee_jobs.id::text
              AND t.status IN ('queued', 'leased', 'running'))
        RETURNING id
        """,
      )
      rows = await cur.fetchall()
    await conn.commit()
  return len(rows)

async def db_close_abandoned_downloads() -> list[dict]:
  """Downloads still marked as under way although their queue task has ended for good (its worker
  died at the last attempt, or it failed outside the download itself): they are closed. Each row is
  returned to ONE caller only. `recent`: the task ended less than an hour ago."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        WITH abandoned AS (
          SELECT j.id, t.status AS task_status, coalesce(t.finished_at > now() - interval '1 hour', false) AS recent
          FROM orphee_jobs j
          JOIN LATERAL (
            SELECT status, finished_at FROM orphee_tasks
            WHERE related_entity_type = 'video_job' AND related_entity_id::text = j.id::text
            ORDER BY created_at DESC LIMIT 1) t ON true
          WHERE j.status = ANY(%(active)s) AND t.status IN ('failed', 'cancelled')
        )
        UPDATE orphee_jobs j SET
          status = CASE WHEN a.task_status = 'cancelled' THEN 'cancelled' ELSE 'failed' END,
          error = CASE WHEN a.task_status = 'cancelled' THEN j.error ELSE %(error)s END
        FROM abandoned a
        WHERE j.id = a.id AND j.status = ANY(%(active)s)
        RETURNING j.id::text AS id, j.user_id::text AS user_id, j.title, j.status, a.recent
        """,
        {"active": list(ACTIVE_STATUSES), "error": INTERRUPTED_MESSAGE},
      )
      rows = await cur.fetchall()
    await conn.commit()
  return [dict(row) for row in rows]


INTERRUPTED_MESSAGE = "Le téléchargement a été interrompu. Relance-le."


async def db_increment_user_metrics(user_id: str, duration_seconds: int, clips_used: int) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_users SET
        total_videos_created   = total_videos_created   + 1,
        total_duration_seconds = total_duration_seconds + %s,
        total_clips_used       = total_clips_used       + %s
      WHERE id = %s
      """,
      (duration_seconds, clips_used, user_id),
    )


async def db_increment_metrics(duration_seconds: int, clips_used: int) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_metrics SET
        total_videos_created   = total_videos_created   + 1,
        total_duration_seconds = total_duration_seconds + %s,
        total_clips_used       = total_clips_used       + %s
      """,
      (duration_seconds, clips_used),
    )
