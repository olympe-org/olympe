"""Vérifie précisément OÙ se situe le blocage pour un appel Gemini/Whisper
(asyncio.to_thread) plus long que le délai de grâce (brief phase A,
résistance, suite, 2026-11-18) — avant d'implémenter quoi que ce soit.

Hypothèse à trancher : task.cancel() sur une coroutine qui attend
asyncio.to_thread lève-t-il CancelledError immédiatement côté asyncio (le
thread continuant en dessous, orphelin), ou le blocage est-il ailleurs
(fermeture de l'executor par défaut / jointure des threads à la sortie) ?
"""
import asyncio
import subprocess
import sys
import textwrap
import threading
import time

import pytest


async def test_cancelling_a_task_awaiting_to_thread_unblocks_quickly():
  """La coroutine qui attend to_thread doit être débloquée (CancelledError)
  en bien moins d'une seconde, même si l'appel sous-jacent dure 3s — la
  demande d'annulation n'attend PAS la fin du thread pour être délivrée."""
  thread_finished = threading.Event()

  def blocking_call():
    time.sleep(3)
    thread_finished.set()  # jamais vu par ce test si tout se passe comme prévu

  run_task = asyncio.create_task(asyncio.to_thread(blocking_call))
  await asyncio.sleep(0.05)  # laisse le thread réellement démarrer

  start = time.monotonic()
  run_task.cancel()
  await asyncio.gather(run_task, return_exceptions=True)
  elapsed = time.monotonic() - start

  assert run_task.cancelled()
  assert elapsed < 1.0, f"la coroutine est restée bloquée {elapsed:.2f}s au lieu d'être débloquée tout de suite"
  # Le thread sous-jacent, lui, continue réellement en arrière-plan — il
  # n'est PAS interrompu par l'annulation (impossible en Python).
  assert not thread_finished.is_set()


async def test_code_after_cancellation_runs_promptly_even_though_thread_is_still_alive():
  """Simule exactement la séquence de worker.py : cancel() puis une action
  de nettoyage (ex. relâcher le bail) juste après — cette action doit
  s'exécuter tout de suite, pas après la fin du thread orphelin."""
  thread_finished = threading.Event()

  def blocking_call():
    time.sleep(3)
    thread_finished.set()

  run_task = asyncio.create_task(asyncio.to_thread(blocking_call))
  await asyncio.sleep(0.05)
  run_task.cancel()
  await asyncio.gather(run_task, return_exceptions=True)

  cleanup_done_at = time.monotonic()
  # "Relâcher le bail" simulé par une simple marque temporelle.
  released_at = time.monotonic()

  assert released_at - cleanup_done_at < 0.1
  assert not thread_finished.is_set()  # le thread tourne toujours, sans bloquer ce qui précède


def test_process_exit_is_delayed_by_the_orphaned_thread_not_by_cancellation():
  """LE vrai test décisif : un process Python entier, qui annule sa tâche
  puis cherche à sortir, met-il ~3s (durée du thread orphelin) ou ~0.05s
  (durée réelle avant l'annulation) à rendre la main ? Si ~3s : c'est bien
  la fermeture de l'executor par défaut (asyncio.run()) ou l'atexit de
  concurrent.futures.thread qui bloque la sortie du process, PAS
  l'annulation elle-même (déjà prouvée rapide ci-dessus)."""
  script = textwrap.dedent("""
    import asyncio, time

    t0 = time.monotonic()

    async def main():
      t = asyncio.create_task(asyncio.to_thread(time.sleep, 3))
      await asyncio.sleep(0.05)
      t.cancel()
      try:
        await t
      except asyncio.CancelledError:
        pass
      print(f"CANCELLED_AT {time.monotonic() - t0:.3f}", flush=True)

    asyncio.run(main())
    print(f"ASYNCIO_RUN_RETURNED_AT {time.monotonic() - t0:.3f}", flush=True)
  """)

  start = time.monotonic()
  proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=10)
  total_elapsed = time.monotonic() - start

  lines = {l.split()[0]: float(l.split()[1]) for l in proc.stdout.strip().splitlines()}
  assert lines["CANCELLED_AT"] < 1.0  # l'annulation elle-même est rapide
  # Mais le PROCESS dans son ensemble (asyncio.run() -> shutdown_default_executor,
  # ou l'atexit de concurrent.futures.thread à défaut) ne rend la main qu'après
  # la fin du thread orphelin (~3s) — c'est CE blocage qu'il faut contourner,
  # pas l'annulation de la tâche elle-même.
  assert total_elapsed >= 2.5, (
    f"le process est sorti en {total_elapsed:.2f}s — si <2.5s, l'hypothèse "
    f"(executor/atexit) est fausse, à revoir avant d'implémenter quoi que ce soit"
  )
