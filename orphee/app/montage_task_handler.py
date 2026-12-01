"""Bridge between the queue and montage rendering (montage/render_job.py): task type
`montage_render`, on the `video` queue.

- admin switch `kill_switch_renders`: a render claimed while it is on goes back to the queue
  without consuming an attempt;
- failure: retried if transient (shown `queued`), else `failed`; the batch is closed, with one
  e-mail, once all its renders are finished;
- cancellation: status `cancelled`, intermediate files kept for a relaunch.
Rendering consumes no credit."""
import traceback
from datetime import datetime, timezone

from . import admin_settings, montage_store, task_queue
from .config import MONTAGE_RENDERS_PAUSED_RETRY_SECONDS
from .montage.render_job import run_render
from .montage.scene import Scene
from .montage.timing import clip_duration, total_duration
from .services.clipper_errors import ClipperError, error_kind_for_code
from .services.email import send_montage_batch_report
from .storage import quota, reservations
from .storage.settings import load_policy

QUEUE_NAME = "video"
TASK_TYPE = "montage_render"
RELATED_ENTITY_TYPE = "montage_render"
DEFAULT_BATCH_TITLE = "Montage"


async def finalize_batch_if_complete(batch_id: str) -> None:
  """Sends the batch e-mail once, when all its renders are finished."""
  renders = await montage_store.list_batch_renders(batch_id)
  if not renders or any(r["status"] not in montage_store.TERMINAL_STATUSES for r in renders):
    return
  if not await montage_store.claim_batch_email(batch_id):
    return
  batch = await montage_store.get_batch(batch_id)
  await send_montage_batch_report(str(batch["user_id"]), batch.get("title") or DEFAULT_BATCH_TITLE, renders,
                                 str(batch["project_id"]) if batch.get("project_id") else None, batch_id=str(batch_id))
  # Batch finished: the quota is checked ONCE (one eviction pass, one e-mail), never while renders run.
  try:
    await quota.evict_after_batch(str(batch["user_id"]), [str(r["id"]) for r in renders])
  except Exception as e:  # never blocks a successful render
    print(f"[storage] éviction après lot {batch_id} échouée : {e!r}")


def _is_final(task: dict, error_kind: str) -> bool:
  return error_kind == task_queue.PERMANENT or task["attempt"] >= task["max_attempts"]


async def estimate_render_bytes(render_id: str) -> int:
  """Space of a render: the final video (scene duration), the downloaded 1080p segments (sum of the
  extracts) and the prepared clips."""
  render = await montage_store.get_render(render_id)
  scene = Scene.model_validate((await montage_store.get_scene(str(render["scene_id"])))["scene"])
  source_minutes = sum(clip_duration(clip) for clip in scene.timeline) / 60
  return reservations.estimate_render(await load_policy(), total_duration(scene) / 60, source_minutes)


async def handle_montage_render(task: dict, lease: task_queue.TaskLease) -> None:
  render_id = task["payload"]["render_id"]
  if await admin_settings.get_effective("kill_switch_renders", False):
    await montage_store.update_render(render_id, status=montage_store.QUEUED, message="Rendus suspendus par l'équipe, en attente.")
    raise task_queue.TaskRequeueWithoutAttempt("Rendus suspendus (kill switch).", MONTAGE_RENDERS_PAUSED_RETRY_SECONDS)
  try:
    needed = await estimate_render_bytes(render_id)
    async with reservations.reservation(lease, reservations.KIND_RENDER, needed):
      await run_render(render_id, lease)
  except task_queue.TaskRequeueWithoutAttempt:
    await montage_store.update_render(render_id, status=montage_store.QUEUED, message="En attente d'une ressource.")
    raise
  except Exception as e:
    error = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", "Erreur interne inattendue pendant le rendu.")
    if not isinstance(e, ClipperError):
      print(f"[montage] render={render_id} erreur inattendue : {e!r}\n{traceback.format_exc()}")
    kind = error_kind_for_code(error.code)
    if _is_final(task, kind):
      await montage_store.update_render(
        render_id, status=montage_store.FAILED, message=error.message, error=error.message, error_code=error.code,
        error_action=error.action, finished_at=datetime.now(timezone.utc),
      )
      render = await montage_store.get_render(render_id)
      await finalize_batch_if_complete(str(render["batch_id"]))
    else:
      await montage_store.update_render(render_id, status=montage_store.QUEUED, message="Échec temporaire, nouvelle tentative prévue.")
    raise task_queue.TaskBusinessFailure(f"{error.code}: {e}", error_kind=kind)
  render = await montage_store.get_render(render_id)
  await finalize_batch_if_complete(str(render["batch_id"]))


async def handle_montage_render_cancelled(task: dict) -> None:
  render_id = task["payload"]["render_id"]
  render = await montage_store.get_render(render_id)
  if not render or render["status"] != montage_store.DONE:      # too late otherwise: the video stays
    await montage_store.update_render(
      render_id, status=montage_store.CANCELLED, message="Rendu annulé.", finished_at=datetime.now(timezone.utc),
    )
  render = await montage_store.get_render(render_id)
  await finalize_batch_if_complete(str(render["batch_id"]))


TASK_HANDLERS = {TASK_TYPE: handle_montage_render}
TASK_CANCEL_HOOKS = {TASK_TYPE: handle_montage_render_cancelled}
