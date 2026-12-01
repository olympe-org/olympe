"""Event bus of the live streams: one LISTEN connection in the API wakes them almost instantly on
NOTIFY (payload: the task id), reconnects by itself and falls back to slow polling while down.
Only a latency optimisation, never a dependency."""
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
    """Waits for a NOTIFY or the fallback delay. Never raises: callers read the database anyway."""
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


# One LISTEN connection for the whole API process (started in main.py).
bus = TaskEventBus()
