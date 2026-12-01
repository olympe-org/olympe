"""Bridge between the generic queue and plain downloads (services/download_pipeline.py).

Downloads have their own server-wide slot (RESOURCE_DOWNLOAD) and share the proxy circuit breaker
with the clipper (RESOURCE_PI_DOWNLOAD), since there is a single proxy. For live progress and
cancellation see job_store.set_progress_reporter and TASK_CANCEL_HOOKS."""
from . import job_store, task_queue
from .storage import fsops, paths, reservations
from .storage.settings import load_policy
from .config import DOWNLOAD_UNKNOWN_MAX_MB, PI_CIRCUIT_BREAKER_OPEN_SECONDS, RESOURCE_CONTENTION_RETRY_SECONDS
from .services.download_pipeline import run_download_pipeline
from .services.email import send_video_failed
from .services.pi_circuit_breaker import record_pi_download_outcome

QUEUE_NAME = "video"
TASK_TYPE = "video_download"


async def handle_video_download(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  if task.get("progress"):      # what a previous attempt reached: this one starts again from nothing
    await task_queue.update_progress(lease.task_id, lease.worker_id, lease.lease_token, {})

  minutes = (payload.get("duration") or payload.get("source_duration") or 0) / 60 or None
  needed = reservations.estimate_download(await load_policy(), minutes)
  if payload.get("unknown_duration"):       # reserve what the size limit allows: parts, then the merged file
    needed = max(needed, 2 * DOWNLOAD_UNKNOWN_MAX_MB * 1024 * 1024)
  async with reservations.reservation(lease, reservations.KIND_DOWNLOAD, needed):
    await _run_video_download(task, lease)


async def _run_video_download(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  job_id = payload["job_id"]

  # Proxy circuit breaker, checked before any work: a task that cannot use the proxy now is requeued
  # without consuming an attempt.
  if not await task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Téléchargement via le proxy résidentiel temporairement indisponible (disjoncteur ouvert).",
      retry_delay_seconds=PI_CIRCUIT_BREAKER_OPEN_SECONDS,
    )

  # server-wide limit on plain downloads: one slot for the whole task
  if not await task_queue.acquire_resource_slot(task_queue.RESOURCE_DOWNLOAD, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Aucun créneau de téléchargement libre pour le moment.", retry_delay_seconds=RESOURCE_CONTENTION_RETRY_SECONDS,
    )

  # Relays the progress set by update_job inside the pipeline to orphee_tasks.progress, rate limited.
  job_store.set_progress_reporter(task_queue.ProgressReporter(lease))
  try:
    # run_download_pipeline handles its own failures and does not raise on a normal one, so the job is
    # read back to report its real outcome.
    technical_error = await run_download_pipeline(
      job_id, payload["user_id"],
      payload["url"], payload.get("start_time"), payload.get("duration"), payload.get("source_duration"),
      # A task queued before qualities existed keeps the old cap.
      payload.get("quality") or "720p",
      # Another attempt is left: a failure that may pass is then neither shown nor mailed.
      retry_possible=task.get("attempt", 1) < task.get("max_attempts", 1),
    )

    job = await job_store.db_get_job(job_id)
    ok = job is not None and job["status"] == job_store.DONE
    # `job.error` is the message for the person: the proxy breaker reads the technical one.
    reason = technical_error or (job.get("error") if job else None)
    await record_pi_download_outcome(apply_proxy=True, ok=ok, error_message=reason)

    failed = technical_error is not None or (job is not None and job["status"] == job_store.FAILED)
    if job is not None and job["status"] != job_store.DONE and failed:
      kind = task_queue.PERMANENT if getattr(technical_error, "permanent", False) else task_queue.TRANSIENT
      raise task_queue.TaskBusinessFailure(reason or "Téléchargement échoué.", error_kind=kind)
  finally:
    job_store.set_progress_reporter(None)
    # always released, whatever the outcome
    await task_queue.release_resource_slot(task_queue.RESOURCE_DOWNLOAD, lease)


async def handle_video_download_cancelled(task: dict) -> None:
  """Called by worker.py after the subprocesses are killed. A cancelled download cannot resume: partial
  files are removed and the job is marked cancelled."""
  payload = task["payload"]
  job_id, user_id = payload["job_id"], payload["user_id"]
  job = await job_store.db_get_job(job_id)
  if job and job["status"] == job_store.DONE:
    return                      # the cancellation came too late: the finished video and its file stay
  await job_store.db_update_job_status(job_id, job_store.CANCELLED)
  fsops.delete_quietly(paths.job_dir(user_id, job_id), "téléchargement annulé")


async def close_abandoned_downloads() -> int:
  """Called by the worker's reaper loop: a download never stays "waiting" once its task has ended."""
  closed = await job_store.db_close_abandoned_downloads()
  for job in closed:
    print(f"[download] job={job['id']} clos ({job['status']}) : sa tâche était terminée")
    fsops.delete_quietly(paths.job_dir(job["user_id"], job["id"]), "téléchargement interrompu")
    # No mail for an old leftover: only for what has just happened.
    if job["status"] == job_store.FAILED and job["recent"]:
      await send_video_failed(job["user_id"], job["id"], job["title"] or job["id"], job_store.INTERRUPTED_MESSAGE,
                              clip_count=1, template="download")
  return len(closed)


TASK_HANDLERS = {
  TASK_TYPE: handle_video_download,
}

TASK_CANCEL_HOOKS = {
  TASK_TYPE: handle_video_download_cancelled,
}
