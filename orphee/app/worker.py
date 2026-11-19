"""Entrypoint du service worker (brief phase A) — un seul service pour
l'instant (WORKER_QUEUES="clipper"), prêt à être scindé en plusieurs
services Docker dès la phase D (ex. orphee-worker-render) sans changer ce
fichier, seulement la config.

Démarré via `python -m app.worker` (voir entrypoint.sh, ROLE=worker)."""
import asyncio
import os
import signal
import sys
import time

from . import log_setup

log_setup.install("worker")  # avant tout print() — voir log_setup.py

from . import job_store, task_queue
from .storage import cleaner, reservations
from .clipper_task_handler import TASK_CANCEL_HOOKS as _CLIPPER_CANCEL_HOOKS, TASK_HANDLERS as _CLIPPER_TASK_HANDLERS
from .montage_task_handler import (
  TASK_CANCEL_HOOKS as _MONTAGE_CANCEL_HOOKS, TASK_HANDLERS as _MONTAGE_TASK_HANDLERS,
)
from .video_download_task_handler import (
  TASK_CANCEL_HOOKS as _VIDEO_CANCEL_HOOKS, TASK_HANDLERS as _VIDEO_TASK_HANDLERS,
)

# Brief, tâche 6, 2026-11-18 : un seul service worker en phase A/B (comme
# WORKER_QUEUES l'anticipait déjà) — fusionne les handlers des deux
# domaines, aucune collision de task_type possible (préfixés différemment).
TASK_HANDLERS = {**_CLIPPER_TASK_HANDLERS, **_VIDEO_TASK_HANDLERS, **_MONTAGE_TASK_HANDLERS}
# Appelé APRÈS une annulation réelle (brief, suite tâche 6, 2026-11-18) —
# optionnel par type de tâche : certains types n'ont rien à nettoyer
# (ex. clipper_transcribe_extract, pas de fichiers propres à lui).
TASK_CANCEL_HOOKS = {**_CLIPPER_CANCEL_HOOKS, **_VIDEO_CANCEL_HOOKS, **_MONTAGE_CANCEL_HOOKS}
from .config import (
  RESOURCE_SLOTS_ANALYSIS, RESOURCE_SLOTS_DOWNLOAD, RESOURCE_SLOTS_FFMPEG_CPU, RESOURCE_SLOTS_GEMINI,
  RESOURCE_SLOTS_PI_DOWNLOAD,
  RESOURCE_SLOTS_TRANSCRIPTION,
  WORKER_CONCURRENCY, WORKER_HEARTBEAT_SECONDS, WORKER_LEASE_SECONDS,
  WORKER_MAX_CONCURRENT_TASKS_PER_USER, WORKER_QUEUES, WORKER_REAPER_INTERVAL_SECONDS,
  WORKER_SHUTDOWN_GRACE_SECONDS,
)

WORKER_ID = task_queue.new_worker_id()
_shutdown = asyncio.Event()


def _request_shutdown(*_args) -> None:
  print(f"[worker] {WORKER_ID} : signal d'arrêt reçu, arrêt des nouvelles prises de tâches.")
  _shutdown.set()


async def _reaper_loop() -> None:
  while not _shutdown.is_set():
    try:
      await task_queue.reap_stalled_tasks(WORKER_ID)
    except Exception as e:
      print(f"[worker] reaper erreur : {e}")
    try:
      # Libère les créneaux de ressources (brief phase B, tâche 2,
      # 2026-11-18) orphelins pour la même raison qu'un bail expiré ci-dessus
      # (worker mort/gelé) — même boucle, même cadence.
      await task_queue.release_orphaned_resource_slots()
    except Exception as e:
      print(f"[worker] reaper créneaux erreur : {e}")
    try:
      # Libère les réservations d'espace disque des tâches mortes (une
      # tâche terminée libère la sienne elle-même ; ceci rattrape les crashs).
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
    pass  # l'erreur réelle est relue via run_task.exception() par l'appelant


def _kill_subprocesses_for(related_entity_id) -> None:
  """Termine tout sous-process ffmpeg/yt-dlp encore enregistré pour cette
  tâche (brief phase A, résistance, suite, 2026-11-18) — annuler la
  coroutine qui les attend (await process.communicate()) la débloque bien
  (contrairement à asyncio.to_thread, ce sont de vrais objets asyncio), mais
  ne tue JAMAIS le sous-process lui-même : sans ça, il continuerait de
  tourner, orphelin, après l'abandon de la tâche."""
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
  """La libération du bail doit avoir lieu même si la tâche ne répond plus
  (brief phase A, résistance, suite, 2026-11-18) — un hoquet DB ici ne doit
  pas empêcher le worker de continuer/sortir ; le bail finira par expirer
  et le reaper le reprendra, au pire."""
  try:
    await task_queue.release_task(lease)
  except Exception as e:
    print(f"[worker] task={lease.task_id} : échec de la libération explicite du bail ({e}) — expirera naturellement.")


async def _handle_real_cancellation(task: dict, lease: task_queue.TaskLease) -> None:
  """Annulation RÉELLE demandée par l'utilisateur (brief, suite tâche 6,
  2026-11-18) — distincte d'une perte de bail ou d'un arrêt propre du
  worker : la tâche ne doit JAMAIS être reprise. Ordre important : tuer les
  sous-process AVANT le nettoyage éventuel (TASK_CANCEL_HOOKS) — tant que
  le process n'est pas mort, il peut encore écrire sur les fichiers que le
  hook va nettoyer juste après."""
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
    # Annulée pendant qu'elle était encore 'queued' (brief, suite tâche 6,
    # 2026-11-18) — jamais démarrée, pas la peine de lancer le handler pour
    # l'annuler tout de suite après.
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
        # Fencing perdu (brief phase A, point 1) : un autre worker possède
        # déjà cette tâche côté base. On annule et on n'écrit RIEN côté
        # file — ni complete_task ni fail_task, qui échoueraient de toute
        # façon sur le lease_token périmé, mais on ne tente même pas.
        print(f"[worker] bail perdu task={lease.task_id} — annulation, aucune écriture métier supplémentaire.")
        run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)
        _kill_subprocesses_for(task.get("related_entity_id"))
        return

      if heartbeat.cancel_requested.is_set():
        # Annulation utilisateur détectée VIA LE HEARTBEAT (brief, suite
        # tâche 6, 2026-11-18) — DELETE /jobs/{id} ou l'équivalent clipper a
        # posé cancel_requested ; ce worker la découvre à son prochain
        # battement (même cadence que WORKER_HEARTBEAT_SECONDS).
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
          # L'annulation d'une coroutine bloquée sur asyncio.to_thread (appel
          # Gemini/Whisper) se propage PROMPTEMENT côté asyncio (vérifié par
          # test, brief phase A, résistance, suite, 2026-11-18) — le thread
          # sous-jacent continue, orphelin, mais ne bloque PAS cette suite.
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
    # Contention passagère (créneau de ressource plein, ou disjoncteur
    # ouvert) — PAS un échec de la tâche (brief phase B, tâche 2,
    # 2026-11-18) : remise en file sans consommer de tentative.
    print(f"[worker] task={lease.task_id} contention ({error}) — remise en file sans tentative consommée.")
    await task_queue.requeue_without_consuming_attempt(lease, error.retry_delay_seconds)
  else:
    # TaskBusinessFailure (brief phase A, résistance, 2026-11-18) porte son
    # propre error_kind (déduit du code métier clipper) — tout autre type
    # d'exception est un bug/incident d'infra inattendu, 'transient' par
    # défaut (quelques tentatives bornées par max_attempts valent mieux
    # qu'un abandon immédiat sur un simple blip).
    error_kind = getattr(error, "error_kind", task_queue.TRANSIENT)
    label = "échec métier" if isinstance(error, task_queue.TaskBusinessFailure) else "erreur inattendue"
    print(f"[worker] task={lease.task_id} {label} ({error_kind}) : {error!r}")
    await task_queue.fail_task(lease, str(error), error_kind)  # backoff exponentiel + jitter par défaut (brief tâche 2)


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
  print(f"[worker] {WORKER_ID} démarré — files={WORKER_QUEUES}, concurrence={WORKER_CONCURRENCY}")
  # Fait correspondre les créneaux de ressources partagées à la config
  # actuelle (brief phase B, tâche 2, 2026-11-18) — idempotent, sûr à
  # appeler à chaque démarrage de worker même s'il y en a plusieurs.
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
    # Pas supporté sur toutes les plateformes (ex. Windows) — hors cible de
    # prod (Docker/Linux) mais évite un crash si lancé ailleurs en test.
    signal.signal(signal.SIGTERM, _request_shutdown)
    signal.signal(signal.SIGINT, _request_shutdown)

  slots = [asyncio.create_task(_run_one_slot(i)) for i in range(WORKER_CONCURRENCY)]
  reaper = asyncio.create_task(_reaper_loop())
  storage_cleaner = asyncio.create_task(cleaner.cleaner_loop(_shutdown))
  await asyncio.gather(*slots, reaper, storage_cleaner)
  print(f"[worker] {WORKER_ID} arrêté proprement.")


if __name__ == "__main__":
  asyncio.run(main())
  # os._exit() plutôt qu'une sortie normale (brief phase A, résistance,
  # suite, 2026-11-18) : si une tâche a dû être annulée pendant le délai de
  # grâce, le thread de son appel Gemini/Whisper (asyncio.to_thread) peut
  # encore tourner, orphelin — la fermeture normale de l'interpréteur (via
  # asyncio.run() -> shutdown_default_executor(), ou l'atexit de
  # concurrent.futures.thread à défaut) ATTEND la fin de ce thread avant de
  # rendre la main, ce qui annulerait tout l'intérêt d'avoir déjà relâché le
  # bail. Le travail important (relâcher le bail, terminer les
  # sous-process) est déjà fait à ce point — os._exit() saute le reste du
  # nettoyage Python (buffers non vidés par défaut : on les vide nous-mêmes
  # juste avant) et termine le process immédiatement.
  sys.stdout.flush()
  sys.stderr.flush()
  os._exit(0)
