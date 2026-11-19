"""Pont entre la file générique (task_queue.py) et le téléchargement simple
existant (routers/video.py._run_download_pipeline) — brief phase B, tâche
6, 2026-11-18. Migre POST /jobs/download de BackgroundTasks (même process
que l'API) vers la file : son propre créneau de ressource GLOBAL
(RESOURCE_DOWNLOAD, tenu pour toute la durée de la tâche, même esprit que
RESOURCE_ANALYSIS pour le clipper) et le disjoncteur Pi/proxy résidentiel
déjà construit pour le clipper (RESOURCE_PI_DOWNLOAD — même ressource
PHYSIQUE, un seul Pi, donc un seul disjoncteur pour les deux usages).

Forme de la réponse HTTP de POST /jobs/download INCHANGÉE (le routeur
enfile puis répond immédiatement, exactement comme avant avec
BackgroundTasks). Progression en direct et annulation réelle (brief, suite
tâche 6, 2026-11-18) : voir job_store.set_progress_reporter et
TASK_CANCEL_HOOKS ci-dessous — plus aucune régression par rapport à
l'ancien comportement BackgroundTasks."""
from . import job_store, task_queue
from .storage import fsops, paths, reservations
from .storage.settings import load_policy
from .config import PI_CIRCUIT_BREAKER_OPEN_SECONDS, RESOURCE_CONTENTION_RETRY_SECONDS
from .routers.video import _run_download_pipeline
from .services.pi_circuit_breaker import record_pi_download_outcome

QUEUE_NAME = "video"
TASK_TYPE = "video_download"


async def handle_video_download(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]

  minutes = (payload.get("duration") or payload.get("source_duration") or 0) / 60 or None
  needed = reservations.estimate_download(await load_policy(), minutes)
  async with reservations.reservation(lease, reservations.KIND_DOWNLOAD, needed):
    await _run_video_download(task, lease)


async def _run_video_download(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  job_id = payload["job_id"]

  # Disjoncteur Pi/proxy (brief phase B, tâche 2) — vérifié AVANT tout
  # travail : une tâche qui ne peut pas utiliser le proxy résidentiel pour
  # le moment doit repartir en file sans consommer de tentative, pas échouer.
  if not await task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Téléchargement via le proxy résidentiel temporairement indisponible (disjoncteur ouvert).",
      retry_delay_seconds=PI_CIRCUIT_BREAKER_OPEN_SECONDS,
    )

  # Limite GLOBALE de concurrence sur les téléchargements simples (brief,
  # tâche 6) — un créneau tenu pour TOUTE la durée de cette tâche.
  if not await task_queue.acquire_resource_slot(task_queue.RESOURCE_DOWNLOAD, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Aucun créneau de téléchargement libre pour le moment.", retry_delay_seconds=RESOURCE_CONTENTION_RETRY_SECONDS,
    )

  # Brief, suite tâche 6, 2026-11-18 : reflète la progression (status/
  # message posés par update_job à l'intérieur du pipeline existant) vers
  # orphee_tasks.progress, à débit limité — le SSE de routers/video.py la
  # relaie ensuite, même forme d'événements qu'avant la migration.
  job_store.set_progress_reporter(task_queue.ProgressReporter(lease))
  try:
    # _run_download_pipeline absorbe elle-même ses échecs (status=failed
    # posé en DB, email envoyé) et ne lève jamais pour un échec normal —
    # donc APRÈS l'appel, on relit l'état réel du job (même principe que
    # clipper_task_handler.handle_clipper_analysis, brief phase A,
    # résistance : "sinon la supervision ment").
    await _run_download_pipeline(
      job_id, payload["user_id"], payload["max_jobs"],
      payload["url"], payload.get("start_time"), payload.get("duration"), payload.get("source_duration"),
    )

    job = await job_store.db_get_job(job_id)
    ok = job is not None and job["status"] == job_store.DONE
    await record_pi_download_outcome(
      apply_proxy=True, ok=ok, error_message=job.get("error") if job else None,
    )

    if job is not None and job["status"] == job_store.FAILED:
      raise task_queue.TaskBusinessFailure(job.get("error") or "Téléchargement échoué.", error_kind=task_queue.TRANSIENT)
  finally:
    job_store.set_progress_reporter(None)
    # Toujours relâché, succès/échec/annulation (même esprit que le bail
    # lui-même et que RESOURCE_ANALYSIS) — jamais laissé tenu par une tâche
    # terminée.
    await task_queue.release_resource_slot(task_queue.RESOURCE_DOWNLOAD, lease)


async def handle_video_download_cancelled(task: dict) -> None:
  """Appelé par worker.py APRÈS avoir tué les sous-processus (brief, suite
  tâche 6, 2026-11-18) — un téléchargement annulé n'a aucune notion de
  reprise (contrairement à une analyse clipper) : ses fichiers partiels
  sont nettoyés, son statut passe à CANCELLED en DB (le process API qui a
  créé le job en mémoire ne recevra jamais cette mise à jour directement,
  mais son propre repli DB dans _sse_generator la verra)."""
  payload = task["payload"]
  job_id, user_id = payload["job_id"], payload["user_id"]
  await job_store.db_update_job_status(job_id, job_store.CANCELLED)
  fsops.delete_quietly(paths.job_dir(user_id, job_id), "téléchargement annulé")


TASK_HANDLERS = {
  TASK_TYPE: handle_video_download,
}

TASK_CANCEL_HOOKS = {
  TASK_TYPE: handle_video_download_cancelled,
}
