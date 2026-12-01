"""Entry point of the worker service (`python -m app.worker`, see entrypoint.sh, ROLE=worker).
The queues it serves are configured by WORKER_QUEUES, so it can be split by configuration only."""
import asyncio
import os
import signal
import sys
import time

from . import log_setup

log_setup.install("worker")  # before any print(), see log_setup.py

from . import job_store, llm_mode, service_status, task_queue
from .storage import cleaner, reservations
from .clipper_task_handler import TASK_CANCEL_HOOKS as _CLIPPER_CANCEL_HOOKS, TASK_HANDLERS as _CLIPPER_TASK_HANDLERS
from .montage_task_handler import (
  TASK_CANCEL_HOOKS as _MONTAGE_CANCEL_HOOKS, TASK_HANDLERS as _MONTAGE_TASK_HANDLERS,
)
from .account.export import TASK_HANDLERS as _EXPORT_TASK_HANDLERS
from .video_download_task_handler import (
  TASK_CANCEL_HOOKS as _VIDEO_CANCEL_HOOKS, TASK_HANDLERS as _VIDEO_TASK_HANDLERS, close_abandoned_downloads,
)

# Handlers of every domain; their task types cannot collide.
TASK_HANDLERS = {**_CLIPPER_TASK_HANDLERS, **_VIDEO_TASK_HANDLERS, **_MONTAGE_TASK_HANDLERS, **_EXPORT_TASK_HANDLERS}
# Called after a real cancellation. Optional: some task types have nothing to clean.
TASK_CANCEL_HOOKS = {**_CLIPPER_CANCEL_HOOKS, **_VIDEO_CANCEL_HOOKS, **_MONTAGE_CANCEL_HOOKS}
from .config import (
  RESOURCE_SLOTS_ANALYSIS, RESOURCE_SLOTS_DOWNLOAD, RESOURCE_SLOTS_FFMPEG_CPU, RESOURCE_SLOTS_GEMINI,
  RESOURCE_SLOTS_PI_DOWNLOAD,
  RESOURCE_SLOTS_TRANSCRIPTION,
  WORKER_CONCURRENCY, WORKER_HEARTBEAT_SECONDS, WORKER_LEASE_SECONDS,
  WORKER_MAX_CONCURRENT_TASKS_PER_USER, WORKER_QUEUES, WORKER_REAPER_INTERVAL_SECONDS,
  WORKER_SHUTDOWN_GRACE_SECONDS, STATUS_HEARTBEAT_SECONDS,
)

WORKER_ID = task_queue.new_worker_id()
_shutdown = asyncio.Event()


def _request_shutdown(*_args) -> None:
  print(f"[worker] {WORKER_ID} : signal d'arrêt reçu, arrêt des nouvelles prises de tâches.")
  _shutdown.set()


async def _heartbeat_loop() -> None:
  """Tells the status page this worker is alive, for the queues it serves."""
  while not _shutdown.is_set():
    try:
      await service_status.heartbeat(list(WORKER_QUEUES))
    except Exception as e:
      print(f"[worker] signal de présence non écrit : {e}")
    try:
      await asyncio.wait_for(_shutdown.wait(), timeout=STATUS_HEARTBEAT_SECONDS)
    except asyncio.TimeoutError:
      pass


async def _reaper_loop() -> None:
  while not _shutdown.is_set():
    try:
      await task_queue.reap_stalled_tasks(WORKER_ID)
    except Exception as e:
      print(f"[worker] reaper erreur : {e}")
    try:
      await close_abandoned_downloads()           # after the reaper: it may just have ended a task
    except Exception as e:
      print(f"[worker] téléchargements abandonnés non clos : {e}")
    try:
      # Releases the resource slots orphaned by dead or frozen workers.
      await task_queue.release_orphaned_resource_slots()
    except Exception as e:
      print(f"[worker] reaper créneaux erreur : {e}")
    try:
      # Releases the disk reservations of dead tasks (a finished task releases its own; this covers crashes).
      await reservations.release_orphaned()
    except Exception as e:
      print(f"[worker] reaper réservations erreur : {e}")
    try:
      await asyncio.wait_for(_shutdown.wait(), timeout=WORKER_REAPER_INTERVAL_SECONDS)
    except asyncio.TimeoutError:
      pass


async def _wait_until_done_or_timeout(run_task: asyncio.Task, timeout: float) -> None:
  try:
    await asyncio.wait_for(asyncio.shield(run_task), timeout=timeout)
  except asyncio.TimeoutError:
    pass
  except Exception:
    pass  # the caller reads the real error with run_task.exception()


def _kill_subprocesses_for(related_entity_id) -> None:
  """Ends the ffmpeg and yt-dlp processes still registered for this task. Cancelling the coroutine
  that awaits them never kills the process, which would keep running on its own."""
  if not related_entity_id:
    return
  job_id = str(related_entity_id)
  for process in job_store.get_processes(job_id):
    try:
      process.terminate()
    except ProcessLookupError:
      pass
  job_store.unregister_process(job_id)


async def _release_no_matter_what(lease: task_queue.TaskLease) -> None:
  """The lease must be released even if the task no longer responds. A database hiccup here must not
  block the worker: the lease would expire and the reaper would take it back."""
  try:
    await task_queue.release_task(lease)
  except Exception as e:
    print(f"[worker] task={lease.task_id} : échec de la libération explicite du bail ({e}) — expirera naturellement.")


async def _handle_real_cancellation(task: dict, lease: task_queue.TaskLease) -> None:
  """Cancellation asked by the user, unlike a lost lease or a shutdown: the task must never resume.
  Order matters: processes are killed BEFORE the cleanup hook, or they could still write files."""
  _kill_subprocesses_for(task.get("related_entity_id"))
  ok = await task_queue.mark_cancelled(lease)
  if not ok:
    print(f"[worker] task={lease.task_id} annulation : bail déjà perdu, statut non posé côté file.")
    return
  hook = TASK_CANCEL_HOOKS.get(task["task_type"])
  if hook is None:
    return
  try:
    await hook(task)
  except Exception as e:
    print(f"[worker] task={lease.task_id} : nettoyage après annulation a échoué ({e}).")


async def _execute_task(task: dict) -> None:
  lease = task_queue.TaskLease(task_id=str(task["id"]), worker_id=WORKER_ID, lease_token=task["lease_token"])
  handler = TASK_HANDLERS.get(task["task_type"])
  if handler is None:
    await task_queue.fail_task(lease, f"type de tâche inconnu : {task['task_type']}", task_queue.PERMANENT)
    return

  if task.get("cancel_requested"):
    # Cancelled while still queued: the handler is not even started.
    print(f"[worker] task={lease.task_id} déjà annulée avant sa prise — jamais démarrée.")
    await _handle_real_cancellation(task, lease)
    return

  await task_queue.mark_running(lease.task_id, lease.worker_id, lease.lease_token)
  heartbeat = task_queue.LeaseHeartbeat(lease, WORKER_HEARTBEAT_SECONDS, WORKER_LEASE_SECONDS).start()
  run_task = asyncio.create_task(handler(task, lease))

  shutdown_deadline: float | None = None
  try:
    while not run_task.done():
      if heartbeat.lost.is_set():
        # Lease lost: another worker owns the task. Cancel and write NOTHING to the queue (any write with
        # the old token would be rejected anyway).
        print(f"[worker] bail perdu task={lease.task_id} — annulation, aucune écriture métier supplémentaire.")
        run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)
        _kill_subprocesses_for(task.get("related_entity_id"))
        return

      if heartbeat.cancel_requested.is_set():
        # User cancellation seen through the heartbeat (cancel_requested is read on every beat).
        print(f"[worker] annulation demandée pour task={lease.task_id} — arrêt et nettoyage.")
        run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)
        await _handle_real_cancellation(task, lease)
        return

      if _shutdown.is_set():
        if shutdown_deadline is None:
          shutdown_deadline = time.monotonic() + WORKER_SHUTDOWN_GRACE_SECONDS
        elif time.monotonic() > shutdown_deadline:
          print(f"[worker] délai de grâce dépassé pour task={lease.task_id}, annulation et remise en file.")
          # Cancelling a coroutine blocked in asyncio.to_thread (Gemini, Whisper) returns promptly; the
          # thread itself keeps running on its own and does not block what follows.
          run_task.cancel()
          await asyncio.gather(run_task, return_exceptions=True)
          _kill_subprocesses_for(task.get("related_entity_id"))
          await _release_no_matter_what(lease)
          return

      await _wait_until_done_or_timeout(run_task, timeout=0.5)
  finally:
    heartbeat.stop()

  error = run_task.exception()
  if error is None:
    ok = await task_queue.complete_task(lease)
    if not ok:
      print(f"[worker] task={lease.task_id} terminée mais bail déjà perdu — résultat ignoré côté file.")
  elif isinstance(error, task_queue.TaskRequeueWithoutAttempt):
    # Temporary contention (no free slot or open breaker) is not a failure: the task goes back to the
    # queue and no attempt is consumed.
    print(f"[worker] task={lease.task_id} contention ({error}) — remise en file sans tentative consommée.")
    await task_queue.requeue_without_consuming_attempt(lease, error.retry_delay_seconds)
  else:
    # TaskBusinessFailure carries its own error_kind. Any other exception is an unexpected incident,
    # treated as transient and bounded by max_attempts.
    error_kind = getattr(error, "error_kind", task_queue.TRANSIENT)
    label = "échec métier" if isinstance(error, task_queue.TaskBusinessFailure) else "erreur inattendue"
    print(f"[worker] task={lease.task_id} {label} ({error_kind}) : {error!r}")
    await task_queue.fail_task(lease, str(error), error_kind)  # exponential backoff with jitter by default


async def _run_one_slot(slot_index: int) -> None:
  queues = WORKER_QUEUES
  while not _shutdown.is_set():
    task = None
    for i in range(len(queues)):
      q = queues[(slot_index + i) % len(queues)]
      task = await task_queue.claim_next_task(q, WORKER_ID, WORKER_LEASE_SECONDS, WORKER_MAX_CONCURRENT_TASKS_PER_USER)
      if task is not None:
        break
    if task is None:
      try:
        await asyncio.wait_for(_shutdown.wait(), timeout=2.0)
      except asyncio.TimeoutError:
        pass
      continue
    await _execute_task(task)


async def main() -> None:
  llm_mode.log_startup("worker")
  print(f"[worker] {WORKER_ID} démarré — files={WORKER_QUEUES}, concurrence={WORKER_CONCURRENCY}")
  # Matches the shared resource slots to the configuration. Idempotent across several workers.
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_PI_DOWNLOAD, RESOURCE_SLOTS_PI_DOWNLOAD)
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_GEMINI, RESOURCE_SLOTS_GEMINI)
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_FFMPEG_CPU, RESOURCE_SLOTS_FFMPEG_CPU)
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_TRANSCRIPTION, RESOURCE_SLOTS_TRANSCRIPTION)
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_ANALYSIS, RESOURCE_SLOTS_ANALYSIS)
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_DOWNLOAD, RESOURCE_SLOTS_DOWNLOAD)
  loop = asyncio.get_running_loop()
  try:
    loop.add_signal_handler(signal.SIGTERM, _request_shutdown)
    loop.add_signal_handler(signal.SIGINT, _request_shutdown)
  except NotImplementedError:
    # Not supported on every platform (e.g. Windows).
    signal.signal(signal.SIGTERM, _request_shutdown)
    signal.signal(signal.SIGINT, _request_shutdown)

  slots = [asyncio.create_task(_run_one_slot(i)) for i in range(WORKER_CONCURRENCY)]
  reaper = asyncio.create_task(_reaper_loop())
  storage_cleaner = asyncio.create_task(cleaner.cleaner_loop(_shutdown))
  presence = asyncio.create_task(_heartbeat_loop())
  await asyncio.gather(*slots, reaper, storage_cleaner, presence)
  print(f"[worker] {WORKER_ID} arrêté proprement.")


if __name__ == "__main__":
  asyncio.run(main())
  # os._exit() on purpose: a Gemini or Whisper thread of a cancelled task may still run, and a normal
  # exit would wait for it, defeating the lease already released. The important work (releasing leases,
  # killing processes) is done; buffers are flushed first.
  sys.stdout.flush()
  sys.stderr.flush()
  os._exit(0)
