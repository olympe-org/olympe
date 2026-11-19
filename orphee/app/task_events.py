"""Bus d'événements SSE pour la file (brief phase A, point 6) : une connexion
LISTEN persistante côté API, réveil quasi instantané des générateurs SSE sur
NOTIFY (payload = id de tâche uniquement), reconnexion automatique, et repli
sur un polling lent (pas rapide) tant que la connexion LISTEN est en panne —
jamais de dépendance dure à ce mécanisme, juste une optimisation de latence.
"""
import asyncio

import psycopg

from .config import DATABASE_URL, SSE_DISCONNECTED_POLL_SECONDS, SSE_SAFETY_TIMEOUT_SECONDS

CHANNEL = "orphee_tasks_channel"


class TaskEventBus:
  def __init__(self) -> None:
    self.connected = False
    self._event = asyncio.Event()
    self._task: asyncio.Task | None = None

  def start(self) -> None:
    self._task = asyncio.create_task(self._listen_loop())

  async def stop(self) -> None:
    if self._task is not None:
      self._task.cancel()

  async def wait_for_change(self) -> None:
    """Attend soit un NOTIFY, soit l'expiration d'un délai de repli — ne
    lève jamais, l'appelant (générateur SSE) relit toujours la base derrière
    quoi qu'il arrive, ce n'est qu'une optimisation de latence."""
    timeout = SSE_SAFETY_TIMEOUT_SECONDS if self.connected else SSE_DISCONNECTED_POLL_SECONDS
    try:
      await asyncio.wait_for(self._event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
      pass

  async def _listen_loop(self) -> None:
    backoff = 1.0
    while True:
      try:
        async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True) as conn:
          await conn.execute(f"LISTEN {CHANNEL}")
          self.connected = True
          backoff = 1.0
          async for _notify in conn.notifies():
            self._event.set()
            self._event = asyncio.Event()
      except asyncio.CancelledError:
        raise
      except Exception as e:
        self.connected = False
        print(f"[task_events] connexion LISTEN perdue, reconnexion dans {backoff:.0f}s : {e}")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30.0)


# Singleton applicatif : une seule connexion LISTEN pour tout le process API
# (démarrée dans main.py), partagée par tous les générateurs SSE.
bus = TaskEventBus()
