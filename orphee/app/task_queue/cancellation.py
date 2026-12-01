"""Cancelling a task, whether it is still queued or already running."""
from typing import Optional
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL
from .common import TaskLease, _KEEPALIVE_KWARGS, _fenced_update


async def mark_cancelled(lease: TaskLease) -> bool:
  """Final cancellation asked by the user: unlike release_task, the task never resumes."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token, "status = 'cancelled', finished_at = now()",
  )


async def cancel_task(task_id: str) -> bool:
  """Cancellation request, set by the API and read by the worker that owns the task, which may be
  another process; hence a column."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "UPDATE orphee_tasks SET cancel_requested = true, updated_at = now() "
        "WHERE id = %s AND status IN ('queued', 'leased', 'running') RETURNING id",
        (task_id,),
      )
      ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def request_cancel(task_id: str) -> Optional[dict]:
  """Flags an active task and, if it is still queued, ends it in the same statement, so that no
  worker can take it in between. Returns the task, with `was_requested` (the flag was already
  there), or None if it had ended. Use task_cancel.cancel, which also cleans up."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        WITH before AS (
          SELECT id, status, cancel_requested FROM orphee_tasks
          WHERE id = %s AND status IN ('queued', 'leased', 'running')
          FOR UPDATE
        )
        UPDATE orphee_tasks t SET
          cancel_requested = true,
          status = CASE WHEN before.status = 'queued' THEN 'cancelled' ELSE t.status END,
          finished_at = CASE WHEN before.status = 'queued' THEN now() ELSE t.finished_at END,
          updated_at = now()
        FROM before WHERE t.id = before.id
        RETURNING t.*, before.cancel_requested AS was_requested
        """,
        (task_id,),
      )
      row = await cur.fetchone()
    await conn.commit()
  return dict(row) if row else None


async def reopen_for_cancellation(task_id: str) -> None:
  """A cancellation whose cleaning failed goes back to the workers, flag kept."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      "UPDATE orphee_tasks SET status = 'queued', finished_at = NULL, run_at = now(), updated_at = now() "
      "WHERE id = %s AND status = 'cancelled' AND cancel_requested",
      (task_id,),
    )
    await conn.commit()
