"""Pont entre la file générique (task_queue.py) et le pipeline clipper
existant (services/clipper_pipeline.py) — brief phase A.

Ne contient aucune logique métier : déballe le payload, relit l'état
CORRECT de la source en direct (jamais le cliché figé au moment de
l'enqueue — une reprise de cette tâche après mort du worker doit repartir de
ce qui est réellement en base maintenant, brief phase A, points 2 et 8), et
appelle run_analysis tel qu'il existe déjà.

run_analysis absorbe elle-même ses échecs (status=failed posé sur la
source, email envoyé) et ne lève jamais pour un échec métier normal — donc
APRÈS l'appel, on relit l'état réel de la source : un échec métier doit
remonter comme un échec de TÂCHE aussi (brief phase A, résistance,
2026-11-18 — "sinon la supervision ment"), jamais comme un 'done' masquant
un FAILED en dessous."""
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

# Brief phase C, tâche 5, 2026-11-18 : transcription Whisper d'UN extrait
# sélectionné — même file que l'analyse principale (pas de nouvelle
# configuration WORKER_QUEUES nécessaire), mais sa propre borne de
# concurrence globale (task_queue.RESOURCE_TRANSCRIPTION, brief phase B,
# tâche 2) pour ne jamais saturer l'API Whisper avec les deux usages combinés.
EXTRACT_TRANSCRIBE_TASK_TYPE = "clipper_transcribe_extract"

# Fichiers d'une source expirés (rétention 48 h) : retéléchargés quand
# l'utilisateur revient — jamais de nouvel appel payant (voir
# services/source_restore.py).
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
      await retention.clear_restore_request(source_id)  # la préparation n'est plus « en cours » : on peut la redemander
    raise task_queue.TaskBusinessFailure(f"{code}: {e}", error_kind=kind)


async def handle_clipper_analysis(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  # Espace disque d'abord : une analyse qui risquerait de remplir le disque
  # attend (remise en file sans tentative consommée) au lieu de démarrer.
  minutes = (float(payload["requested_end"]) - float(payload["requested_start"])) / 60
  needed = reservations.estimate_analysis(await load_policy(), minutes, payload["platform"] == "youtube")
  async with reservations.reservation(lease, reservations.KIND_ANALYSIS, needed):
    await _run_clipper_analysis(task, lease)


async def _run_clipper_analysis(task: dict, lease: task_queue.TaskLease) -> None:
  payload = task["payload"]
  source_id = payload["source_id"]

  # Limite GLOBALE de concurrence sur les analyses (brief, suite tâche 2,
  # 2026-11-18) — un créneau tenu pour TOUTE la durée de cette tâche, tous
  # workers confondus. Aucun créneau libre -> remise en file SANS consommer
  # de tentative (pas un échec : cette tâche n'a même pas commencé à
  # travailler, bloquée par de la contention, brief phase B, tâche 2).
  if not await task_queue.acquire_resource_slot(task_queue.RESOURCE_ANALYSIS, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Aucun créneau d'analyse libre pour le moment.", retry_delay_seconds=RESOURCE_CONTENTION_RETRY_SECONDS,
    )

  try:
    only_steps = set(payload["only_steps"]) if payload.get("only_steps") else None
    # Une étape déjà forcée par une PRÉCÉDENTE tentative de cette même tâche
    # ne doit plus l'être (brief phase A, point 2) — son résultat frais est
    # déjà persisté, la reprise ci-dessous le verra via `resume` comme
    # n'importe quelle étape normalement faite.
    forced_already = set(task.get("forced_steps_done") or [])
    effective_only_steps = (only_steps - forced_already) if only_steps else None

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
    # Toujours relâché, succès ou échec (brief tâche 2, même esprit que le
    # bail lui-même) — jamais laissé tenu par une tâche terminée.
    await task_queue.release_resource_slot(task_queue.RESOURCE_ANALYSIS, lease)


async def handle_clipper_analysis_cancelled(task: dict) -> None:
  """Appelé par worker.py APRÈS avoir tué les sous-processus (brief, suite
  tâche 6, 2026-11-18) — JAMAIS de nettoyage de fichiers ici (contrairement
  au téléchargement simple) : une analyse annulée garde tout ce qui a déjà
  été produit (raw/lowres/audio, tranches Gemini déjà persistées) pour
  qu'un futur /retry reprenne exactement où elle s'est arrêtée, même
  principe qu'un échec transitoire. Aucun crédit n'est consommé : ce point
  n'est jamais atteint (db_record_success n'a jamais été appelé)."""
  source_id = task["payload"]["source_id"]
  await clipper_store.update_source(source_id, status=clipper_store.CANCELLED, message="Analyse annulée.")


TASK_HANDLERS = {
  TASK_TYPE: handle_clipper_analysis,
  EXTRACT_TRANSCRIBE_TASK_TYPE: handle_clipper_transcribe_extract,
  RESTORE_TASK_TYPE: handle_clipper_restore,
}

TASK_CANCEL_HOOKS = {
  TASK_TYPE: handle_clipper_analysis_cancelled,
}
