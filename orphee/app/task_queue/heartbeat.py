"""Keeps a lease alive from a separate thread and reports cancellation requests."""
import threading
import time
import psycopg
from ..config import DATABASE_URL
from .common import TaskLease, _KEEPALIVE_KWARGS


class LeaseHeartbeat:
  def __init__(self, lease: TaskLease, heartbeat_seconds: float, lease_seconds: float):
    self.lease = lease
    self.heartbeat_seconds = heartbeat_seconds
    self.lease_seconds = lease_seconds
    self.lost = threading.Event()
    # A user cancellation (cancel_requested) is detected by the heartbeat itself, on the same connection.
    self.cancel_requested = threading.Event()
    self._stop = threading.Event()
    self._lease_deadline = time.monotonic() + lease_seconds
    self._thread = threading.Thread(target=self._run, daemon=True, name=f"heartbeat-{lease.task_id[:8]}")

  def start(self) -> "LeaseHeartbeat":
    self._thread.start()
    return self

  def stop(self) -> None:
    """normal end: the task was finished by THIS worker, the lease is not lost"""
    self._stop.set()
    self._thread.join(timeout=self.heartbeat_seconds + 5)

  def _run(self) -> None:
    while not self._stop.is_set():
      if self._stop.wait(self.heartbeat_seconds):
        return
      if time.monotonic() > self._lease_deadline:
        # No successful heartbeat for longer than the lease allows: another worker may legitimately own the
        # task, so the lease is declared lost without retrying.
        self.lost.set()
        return
      try:
        ok, cancel_requested = _heartbeat_sync_with_cancel_check(self.lease, self.lease_seconds)
        if ok:
          self._lease_deadline = time.monotonic() + self.lease_seconds
          if cancel_requested:
            self.cancel_requested.set()
        else:
          # No row updated: another worker owns the task already. Lost at once.
          self.lost.set()
          return
      except Exception as e:
        # Transient database error: the lease is only lost past its real deadline (above), but the failure
        # is logged so that repeated ones are visible.
        print(f"[task_queue] heartbeat task={self.lease.task_id} échec transitoire : {e}")


def _heartbeat_sync_with_cancel_check(lease: TaskLease, lease_seconds: float) -> tuple[bool, bool]:
  """Synchronous on purpose: it runs in its own thread, independent of the task's event loop.
  Renews the lease and reads cancel_requested in one query: (lease_renewed, cancel_requested)."""
  with psycopg.connect(DATABASE_URL, connect_timeout=5, autocommit=True, **_KEEPALIVE_KWARGS) as conn:
    with conn.cursor() as cur:
      cur.execute(
        "UPDATE orphee_tasks SET last_heartbeat_at = now(), "
        "leased_until = now() + make_interval(secs => %s), updated_at = now() "
        "WHERE id = %s AND locked_by = %s AND lease_token = %s RETURNING cancel_requested",
        (lease_seconds, lease.task_id, lease.worker_id, lease.lease_token),
      )
      row = cur.fetchone()
      if row is None:
        return False, False
      return True, bool(row[0])
