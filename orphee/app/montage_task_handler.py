"""Pont entre la file (task_queue.py) et le rendu de montage
(montage/render_job.py) — task_type `montage_render`, sur la file `video`
(déjà consommée par le worker quelle que soit la config WORKER_QUEUES en
place ; une file dédiée pourra être introduite en scindant le worker).

- kill switch admin `kill_switch_renders` : un rendu pris pendant qu'il est
  actif repart en file sans consommer de tentative ;
- échec : transitoire -> nouvelle tentative (statut `queued` affiché), sinon
  `failed` définitif ; le lot est clôturé (un seul mail) quand tous ses
  rendus sont terminés ;
- annulation : statut `cancelled`, fichiers intermédiaires conservés pour
  une relance éventuelle.
Le rendu ne consomme aucun crédit."""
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
  """Envoie le mail du lot une seule fois, quand tous ses rendus sont finis."""
  renders = await montage_store.list_batch_renders(batch_id)
  if not renders or any(r["status"] not in montage_store.TERMINAL_STATUSES for r in renders):
    return
  if not await montage_store.claim_batch_email(batch_id):
    return
  batch = await montage_store.get_batch(batch_id)
  await send_montage_batch_report(str(batch["user_id"]), batch.get("title") or DEFAULT_BATCH_TITLE, renders,
                                 str(batch["project_id"]) if batch.get("project_id") else None)
  # Lot terminé : le quota de l'utilisateur est vérifié UNE fois (un seul
  # passage d'éviction, un seul mail), jamais pendant que les rendus tournent.
  try:
    await quota.evict_after_batch(str(batch["user_id"]), [str(r["id"]) for r in renders])
  except Exception as e:  # jamais bloquant pour un rendu réussi
    print(f"[storage] éviction après lot {batch_id} échouée : {e!r}")


def _is_final(task: dict, error_kind: str) -> bool:
  return error_kind == task_queue.PERMANENT or task["attempt"] >= task["max_attempts"]


async def estimate_render_bytes(render_id: str) -> int:
  """Espace d'un rendu : la vidéo finale (durée de la scène) + les segments 1080p
  téléchargés (somme des extraits) + les clips préparés."""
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
  await montage_store.update_render(
    render_id, status=montage_store.CANCELLED, message="Rendu annulé.", finished_at=datetime.now(timezone.utc),
  )
  render = await montage_store.get_render(render_id)
  await finalize_batch_if_complete(str(render["batch_id"]))


TASK_HANDLERS = {TASK_TYPE: handle_montage_render}
TASK_CANCEL_HOOKS = {TASK_TYPE: handle_montage_render_cancelled}
