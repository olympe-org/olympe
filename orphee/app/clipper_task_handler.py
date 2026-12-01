"""Bridge between the generic queue and the clipper pipeline. No business logic: it unpacks the
payload, reads the CURRENT state of the source (never a snapshot taken at enqueue time, so a resume
starts from what the database really holds) and calls run_analysis.

run_analysis handles its own failures and does not raise on a business failure, so the source is
read back afterwards: a failed analysis must also show as a failed task."""
from . import clipper_store, task_queue
from .config import RESOURCE_CONTENTION_RETRY_SECONDS
from .services.clipper_errors import ClipperError, error_kind_for_code
from .services.clipper_extract_transcribe import transcribe_extract
from .services.clipper_pipeline import run_analysis
from .services.source_restore import restore_source_files
from .storage import reservations, retention
from .storage.settings import load_policy

QUEUE_NAME = "clipper"
TASK_TYPE = "clipper_analysis"

# Transcription of ONE selected extract: same queue as the analysis, with its own server-wide limit
# (RESOURCE_TRANSCRIPTION) so that the transcription API is not saturated.
EXTRACT_TRANSCRIBE_TASK_TYPE = "clipper_transcribe_extract"

# A source whose files expired is downloaded again when the user comes back, without any paid call
# (services/source_restore.py).
RESTORE_TASK_TYPE = "clipper_source_restore"
RESTORE_ENTITY_TYPE = "clipper_source_restore"


async def handle_clipper_transcribe_extract(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  try:
    needed = reservations.estimate_transcribe(await load_policy(), minutes=2.0)
    async with reservations.reservation(lease, reservations.KIND_TRANSCRIBE, needed):
      await transcribe_extract(payload["moment_id"], lease=lease)
  except task_queue.TaskRequeueWithoutAttempt:
    raise
  except Exception as e:
    code = e.code if isinstance(e, ClipperError) else "INTERNAL"
    raise task_queue.TaskBusinessFailure(str(e), error_kind=error_kind_for_code(code))


async def handle_clipper_restore(task: dict, lease: task_queue.TaskLease) -> None:
  source_id = task["payload"]["source_id"]
  try:
    source = await clipper_store.db_get_source(source_id) or {}
    minutes = (float(source.get("requested_end_seconds") or 0) - float(source.get("requested_start_seconds") or 0)) / 60
    needed = reservations.estimate_restore(await load_policy(), minutes, source.get("platform") == "youtube")
    async with reservations.reservation(lease, reservations.KIND_RESTORE, needed):
      async with task_queue.resource_slot(task_queue.RESOURCE_DOWNLOAD, lease, RESOURCE_CONTENTION_RETRY_SECONDS):
        await restore_source_files(source_id, lease)
  except task_queue.TaskRequeueWithoutAttempt:
    raise
  except Exception as e:
    code = e.code if isinstance(e, ClipperError) else "INTERNAL"
    kind = error_kind_for_code(code)
    if kind == task_queue.PERMANENT or task["attempt"] >= task["max_attempts"]:
      await retention.clear_restore_request(source_id)  # the preparation is over, so it can be asked again
    raise task_queue.TaskBusinessFailure(f"{code}: {e}", error_kind=kind)


async def handle_clipper_analysis(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  # Disk space first: an analysis that could fill the disk waits, without consuming an attempt.
  minutes = (float(payload["requested_end"]) - float(payload["requested_start"])) / 60
  needed = reservations.estimate_analysis(await load_policy(), minutes, payload["platform"] == "youtube")
  async with reservations.reservation(lease, reservations.KIND_ANALYSIS, needed):
    await _run_clipper_analysis(task, lease)


async def _run_clipper_analysis(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  source_id = payload["source_id"]

  # Server-wide limit on analyses: one slot held for the whole task. Without one the task is requeued
  # without consuming an attempt, since it never started working.
  if not await task_queue.acquire_resource_slot(task_queue.RESOURCE_ANALYSIS, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Aucun créneau d'analyse libre pour le moment.", retry_delay_seconds=RESOURCE_CONTENTION_RETRY_SECONDS,
    )

  try:
    only_steps = set(payload["only_steps"]) if payload.get("only_steps") else None
    # A step forced by an earlier attempt of this task is not forced again: its fresh result is saved
    # and `resume` below treats it as done.
    forced_already = set(task.get("forced_steps_done") or [])
    effective_only_steps = (only_steps - forced_already) if only_steps else None

    # What this worker remembers from an earlier attempt may be older than the database (a retry
    # asked through the API changes it): read it again.
    clipper_store.drop_source_memory(source_id)
    resume = await clipper_store.ensure_source_in_memory(source_id)

    await run_analysis(
      source_id=source_id, user_id=payload["user_id"], url=payload["url"], platform=payload["platform"],
      requested_start=payload["requested_start"], requested_end=payload["requested_end"],
      channel_name=payload.get("channel_name"), video_title=payload.get("video_title"),
      audio_language=payload.get("audio_language"), transcribe=payload.get("transcribe", True),
      resume=resume, only_steps=effective_only_steps, thinking_level=payload.get("thinking_level"),
      lease=lease, attempt=task["attempt"], max_attempts=task["max_attempts"],
    )

    source = await clipper_store.db_get_source(source_id)
    if source is not None and source.get("status") == clipper_store.FAILED:
      raise task_queue.TaskBusinessFailure(
        source.get("error") or "Analyse échouée.",
        error_kind=error_kind_for_code(source.get("error_code") or "INTERNAL"),
      )
  finally:
    # always released, whatever the outcome
    await task_queue.release_resource_slot(task_queue.RESOURCE_ANALYSIS, lease)


async def handle_clipper_analysis_cancelled(task: dict) -> None:
  """Called by worker.py after the subprocesses are killed. No file is removed, unlike for a download:
  a cancelled analysis keeps what it produced so that a retry resumes where it stopped.

  If the analysis is already done (debited or `analyzed`) the cancellation came too late: it stays
  analysed with its moments. Otherwise no credit was consumed."""
  source_id = task["payload"]["source_id"]
  source = await clipper_store.db_get_source(source_id)
  if source and (source.get("credit_consumed_at") is not None or source.get("status") == clipper_store.ANALYZED):
    if source.get("status") != clipper_store.ANALYZED:
      await clipper_store.update_source(source_id, status=clipper_store.ANALYZED, message="Moments prêts.")
    return
  await clipper_store.update_source(source_id, status=clipper_store.CANCELLED, message="Analyse annulée.")


TASK_HANDLERS = {
  TASK_TYPE: handle_clipper_analysis,
  EXTRACT_TRANSCRIBE_TASK_TYPE: handle_clipper_transcribe_extract,
  RESTORE_TASK_TYPE: handle_clipper_restore,
}

TASK_CANCEL_HOOKS = {
  TASK_TYPE: handle_clipper_analysis_cancelled,
}
