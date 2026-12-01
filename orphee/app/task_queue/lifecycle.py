"""Enqueue, claim, progress, completion, retries and recovery of stalled tasks."""
import asyncio
import random
import time
from typing import Optional
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..config import DATABASE_URL, RETRY_BACKOFF_BASE_SECONDS, RETRY_BACKOFF_JITTER_RATIO, RETRY_BACKOFF_MAX_SECONDS
from .common import TRANSIENT, TaskLease, _KEEPALIVE_KWARGS, _fenced_update


async def enqueue_task(
  task_type: str, queue_name: str, user_id: str, payload: dict,
  related_entity_type: Optional[str] = None, related_entity_id: Optional[str] = None,
  max_attempts: int = 3, priority: int = 0,
) -> str:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        INSERT INTO orphee_tasks
          (task_type, queue_name, user_id, payload, related_entity_type, related_entity_id, max_attempts, priority)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (task_type, queue_name, user_id, Jsonb(payload), related_entity_type, related_entity_id, max_attempts, priority),
      )
      row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def claim_next_task(
  queue_name: str, worker_id: str, lease_seconds: int, max_concurrent_per_user: int,
) -> Optional[dict]:
  """SKIP LOCKED with per-user fairness: among due queued tasks, those of users at their running cap are
  excluded, then the user with the fewest running tasks goes first."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        WITH running_counts AS (
          SELECT user_id, count(*) AS n FROM orphee_tasks
          WHERE status IN ('leased', 'running')
          GROUP BY user_id
        ),
        candidate AS (
          SELECT t.id FROM orphee_tasks t
          LEFT JOIN running_counts rc ON rc.user_id = t.user_id
          WHERE t.status = 'queued' AND t.queue_name = %(queue)s AND t.run_at <= now()
            AND coalesce(rc.n, 0) < %(max_per_user)s
          ORDER BY coalesce(rc.n, 0) ASC, t.priority DESC, t.created_at ASC
          FOR UPDATE SKIP LOCKED
          LIMIT 1
        )
        UPDATE orphee_tasks t SET
          status = 'leased',
          locked_by = %(worker_id)s,
          lease_token = t.lease_token + 1,
          leased_until = now() + make_interval(secs => %(lease_seconds)s),
          last_heartbeat_at = now(),
          started_at = coalesce(t.started_at, now()),
          attempt = t.attempt + 1,
          updated_at = now()
        FROM candidate WHERE t.id = candidate.id
        RETURNING t.*
        """,
        {
          "queue": queue_name, "worker_id": worker_id, "lease_seconds": lease_seconds,
          "max_per_user": max_concurrent_per_user,
        },
      )
      row = await cur.fetchone()
    await conn.commit()
  return dict(row) if row else None


async def mark_running(task_id: str, worker_id: str, lease_token: int) -> bool:
  return await _fenced_update(task_id, worker_id, lease_token, "status = 'running'")


async def complete_task(lease: TaskLease, result: Optional[dict] = None) -> bool:
  """Marks the task done. Fenced: if another worker took it over, this is a no-op and the caller must
  trigger no business effect."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token,
    "status = 'done', result = %(result)s, finished_at = now()",
    {"result": Jsonb(result) if result is not None else None},
  )


def compute_backoff_seconds(
  attempt: int, base: float = RETRY_BACKOFF_BASE_SECONDS, max_backoff: float = RETRY_BACKOFF_MAX_SECONDS,
  jitter_ratio: float = RETRY_BACKOFF_JITTER_RATIO,
) -> float:
  """Exponential backoff with jitter: base * 2^(attempt-1), capped at `max_backoff`, plus or minus
  jitter_ratio. The reaper never uses it: a lost worker's task is requeued without delay."""
  exponential = min(base * (2 ** max(0, attempt - 1)), max_backoff)
  jitter = exponential * jitter_ratio
  return max(0.0, exponential + random.uniform(-jitter, jitter))


async def fail_task(
  lease: TaskLease, error: str, error_kind: str, backoff_seconds: Optional[float] = None,
) -> bool:
  """A transient failure with attempts left is requeued with a delay (backoff by default, or an explicit
  one); anything else is final. Fenced like complete_task."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT attempt, max_attempts FROM orphee_tasks WHERE id = %s", (lease.task_id,),
      )
      row = await cur.fetchone()
      if row is None:
        return False
      can_retry = error_kind == TRANSIENT and row["attempt"] < row["max_attempts"]
      delay = backoff_seconds if backoff_seconds is not None else compute_backoff_seconds(row["attempt"])

      if can_retry:
        await cur.execute(
          """
          UPDATE orphee_tasks SET
            status = 'queued', locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL,
            run_at = now() + make_interval(secs => %s), error = %s, error_kind = %s, updated_at = now()
          WHERE id = %s AND locked_by = %s AND lease_token = %s
          RETURNING id
          """,
          (delay, error, error_kind, lease.task_id, lease.worker_id, lease.lease_token),
        )
      else:
        await cur.execute(
          """
          UPDATE orphee_tasks SET
            status = 'failed', error = %s, error_kind = %s, finished_at = now(), updated_at = now()
          WHERE id = %s AND locked_by = %s AND lease_token = %s
          RETURNING id
          """,
          (error, error_kind, lease.task_id, lease.worker_id, lease.lease_token),
        )
      ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def release_task(lease: TaskLease) -> bool:
  """Gives the lease back without recording a failure (clean worker shutdown). The task is queued again
  and resumes from the steps already persisted."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token,
    "status = 'queued', locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL",
  )


async def mark_forced_step_done(task_id: str, step: str) -> None:
  """Records that a forced step (force=true) already ran for this task, so that a later resume does not
  force it again."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      """
      UPDATE orphee_tasks SET forced_steps_done = array_append(forced_steps_done, %s), updated_at = now()
      WHERE id = %s AND NOT (%s = ANY(forced_steps_done))
      """,
      (step, task_id, step),
    )
    await conn.commit()


async def update_progress(task_id: str, worker_id: str, lease_token: int, progress: dict) -> bool:
  return await _fenced_update(
    task_id, worker_id, lease_token, "progress = %(progress)s", {"progress": Jsonb(progress)},
  )


class ProgressReporter:
  """Rate-limited progress writes, safe to call on every output line: at most one write per
  `min_interval_seconds`, the last value winning. Works for any task type."""
  def __init__(self, lease: TaskLease, min_interval_seconds: float = 1.5):
    self.lease = lease
    self.min_interval_seconds = min_interval_seconds
    self._last_write = 0.0

  def report_soon(self, progress: dict) -> None:
    """Non blocking: schedules the write on the running loop and never awaits it. Best effort, a database
    error must not fail the real work."""
    now = time.monotonic()
    if now - self._last_write < self.min_interval_seconds:
      return
    self._last_write = now
    try:
      asyncio.get_running_loop().create_task(self._write(progress))
    except RuntimeError:
      pass  # no running event loop (should not happen)

  async def _write(self, progress: dict) -> None:
    try:
      await update_progress(self.lease.task_id, self.lease.worker_id, self.lease.lease_token, progress)
    except Exception as e:
      print(f"[task_queue] écriture de progression échouée task={self.lease.task_id} : {e}")


async def reap_stalled_tasks(worker_id_for_log: str) -> int:
  """Recovers tasks whose lease expired without a recent heartbeat (dead or frozen worker).

  No lock between workers on purpose: the UPDATE is idempotent and only selects expired leases,
  while an advisory lock held by a killed worker can survive for minutes and block recovery.
  Returns the number of tasks requeued or failed for good."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_tasks SET
          status = CASE WHEN attempt < max_attempts THEN 'queued' ELSE 'failed' END,
          locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL,
          run_at = CASE WHEN attempt < max_attempts THEN now() ELSE run_at END,
          error = 'Worker disparu (bail expiré sans heartbeat).',
          error_kind = 'transient',
          finished_at = CASE WHEN attempt >= max_attempts THEN now() ELSE NULL END,
          updated_at = now()
        WHERE status IN ('leased', 'running') AND leased_until < now()
        RETURNING id
        """,
      )
      reaped = await cur.fetchall()
    await conn.commit()
  if reaped:
    print(f"[task_queue] reaper({worker_id_for_log}) : {len(reaped)} tâche(s) reprise(s)/échouée(s) (bail expiré)")
  return len(reaped)


async def requeue_without_consuming_attempt(lease: TaskLease, delay_seconds: float) -> bool:
  """Requeues WITHOUT counting an attempt (undoes the increment of claim_next_task): the work never
  started because of contention."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token,
    "status = 'queued', locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL, "
    "attempt = attempt - 1, run_at = now() + make_interval(secs => %(delay)s)",
    {"delay": delay_seconds},
  )
