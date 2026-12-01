"""Statuses, resource names, the lease object and the fenced update every task write goes through."""
import uuid
from dataclasses import dataclass
from typing import Optional
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL


# Without TCP keepalives, a connection whose peer died uncleanly (a killed container) can stay
# "alive" for PostgreSQL indefinitely. These detect it in about 20 seconds.
_KEEPALIVE_KWARGS = {"keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3}


QUEUED    = "queued"
RUNNING   = "running"
DONE      = "done"
FAILED    = "failed"
CANCELLED = "cancelled"
TRANSIENT = "transient"
PERMANENT = "permanent"


# Names of the shared resources. Slots are created for all of them (ensure_resource_slots).
RESOURCE_PI_DOWNLOAD  = "pi_download"


RESOURCE_GEMINI        = "gemini"
RESOURCE_FFMPEG_CPU    = "ffmpeg_cpu"
RESOURCE_TRANSCRIPTION = "transcription"


# Held for a WHOLE clipper_analysis task: limits how many analyses run at once across all workers.
RESOURCE_ANALYSIS      = "analysis"


# The same for plain downloads, kept apart so that neither kind starves the other.
RESOURCE_DOWNLOAD      = "download"


class TaskBusinessFailure(Exception):
  """Raised by a handler for a BUSINESS failure. The worker turns it into fail_task(error_kind=...), so
  that a failed analysis also shows as a failed task."""
  def __init__(self, message: str, error_kind: str = TRANSIENT):
    super().__init__(message)
    self.error_kind = error_kind


def new_worker_id() -> str:
  """A short random id: container hostnames are not unique, and `locked_by` is only used for diagnosis."""
  import socket
  return f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class TaskLease:
  """Proof of ownership of a task for one execution. Every write made by that execution is fenced on
  this lease_token."""
  task_id: str
  worker_id: str
  lease_token: int


async def _fenced_update(
  task_id: str, worker_id: str, lease_token: int, set_clause: str, extra_params: Optional[dict] = None,
) -> bool:
  params = dict(extra_params or {})
  params.update({"task_id": task_id, "worker_id": worker_id, "lease_token": lease_token})
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"UPDATE orphee_tasks SET {set_clause}, updated_at = now() "
        f"WHERE id = %(task_id)s AND locked_by = %(worker_id)s AND lease_token = %(lease_token)s "
        f"RETURNING id",
        params,
      )
      ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


class TaskRequeueWithoutAttempt(Exception):
  """Raised by a handler on temporary contention (no free slot or open breaker). This is not a failure:
  the worker requeues the task without consuming an attempt."""
  def __init__(self, reason: str, retry_delay_seconds: float):
    super().__init__(reason)
    self.retry_delay_seconds = retry_delay_seconds
