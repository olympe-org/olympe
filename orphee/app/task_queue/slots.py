"""Server-wide slots limiting how many tasks use a shared resource at once."""
import asyncio
from contextlib import asynccontextmanager
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL
from .common import TaskLease, _KEEPALIVE_KWARGS


async def ensure_resource_slots(resource_name: str, capacity: int) -> None:
  """Sets the number of slots of `resource_name` to `capacity`: adds missing rows and removes FREE
  extra ones only. Called when a worker starts."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT count(*) AS n FROM orphee_task_resource_slots WHERE resource_name = %s", (resource_name,),
      )
      current = (await cur.fetchone())["n"]
      if current < capacity:
        for slot_index in range(current, capacity):
          await cur.execute(
            "INSERT INTO orphee_task_resource_slots (resource_name, slot_index) VALUES (%s, %s) "
            "ON CONFLICT (resource_name, slot_index) DO NOTHING",
            (resource_name, slot_index),
          )
      elif current > capacity:
        await cur.execute(
          "DELETE FROM orphee_task_resource_slots WHERE resource_name = %s AND held_by_task_id IS NULL AND slot_index >= %s",
          (resource_name, capacity),
        )
    await conn.commit()


async def acquire_resource_slot(resource_name: str, lease: TaskLease) -> bool:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    # MATERIALIZED: the free slot is chosen ONCE. Written as `WHERE ... IN (SELECT ... LIMIT 1 FOR
    # UPDATE SKIP LOCKED)`, PostgreSQL may run the sub-query again for each row of the table, and it
    # then locks another slot each time: one task took EVERY free slot (seen with auto_explain).
    cur = await conn.execute(
      """
      WITH free AS MATERIALIZED (
        SELECT resource_name, slot_index FROM orphee_task_resource_slots
        WHERE resource_name = %(resource)s AND held_by_task_id IS NULL
        ORDER BY slot_index LIMIT 1
        FOR UPDATE SKIP LOCKED
      )
      UPDATE orphee_task_resource_slots s
      SET held_by_task_id = %(task_id)s, held_by_worker_id = %(worker_id)s,
          held_by_lease_token = %(lease_token)s, acquired_at = now()
      FROM free
      WHERE s.resource_name = free.resource_name AND s.slot_index = free.slot_index
      RETURNING s.slot_index
      """,
      {
        "resource": resource_name, "task_id": lease.task_id,
        "worker_id": lease.worker_id, "lease_token": lease.lease_token,
      },
    )
    ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def release_resource_slot(resource_name: str, lease: TaskLease) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      """
      UPDATE orphee_task_resource_slots
      SET held_by_task_id = NULL, held_by_worker_id = NULL, held_by_lease_token = NULL, acquired_at = NULL
      WHERE resource_name = %(resource)s AND held_by_task_id = %(task_id)s AND held_by_lease_token = %(lease_token)s
      """,
      {"resource": resource_name, "task_id": lease.task_id, "lease_token": lease.lease_token},
    )
    await conn.commit()


async def release_orphaned_resource_slots() -> int:
  """Frees slots held by a task that no longer runs under that lease token. Called by the reaper."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_task_resource_slots s
        SET held_by_task_id = NULL, held_by_worker_id = NULL, held_by_lease_token = NULL, acquired_at = NULL
        WHERE s.held_by_task_id IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM orphee_tasks t
          WHERE t.id = s.held_by_task_id AND t.lease_token = s.held_by_lease_token AND t.status IN ('leased', 'running')
        )
        RETURNING resource_name
        """,
      )
      released = await cur.fetchall()
    await conn.commit()
  return len(released)


@asynccontextmanager
async def resource_slot(resource_name: str, lease: TaskLease, retry_seconds: float):
  """Waits for a free slot of `resource_name` (polling every `retry_seconds`) and holds it for the
  `async with` block, across all workers."""
  while not await acquire_resource_slot(resource_name, lease):
    await asyncio.sleep(retry_seconds)
  try:
    yield
  finally:
    await release_resource_slot(resource_name, lease)


async def get_resource_slots_summary() -> list[dict]:
  """Occupancy per resource, for admins."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT resource_name, count(*) AS capacity, count(held_by_task_id) AS held
        FROM orphee_task_resource_slots GROUP BY resource_name ORDER BY resource_name
        """,
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]
