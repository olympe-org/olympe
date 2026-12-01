"""Read-only task lookups."""
from typing import Optional
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL
from .common import _KEEPALIVE_KWARGS


async def get_task(task_id: str) -> Optional[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_tasks WHERE id = %s", (task_id,))
      row = await cur.fetchone()
  return dict(row) if row else None


async def get_latest_task_for_entity(related_entity_type: str, related_entity_id: str) -> Optional[dict]:
  """Latest task of a business entity (each creation or retry has its own row): the real scheduling
  state, which the business tables do not know."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_tasks WHERE related_entity_type = %s AND related_entity_id = %s "
        "ORDER BY created_at DESC LIMIT 1",
        (related_entity_type, related_entity_id),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def queue_position(task_id: str) -> Optional[int]:
  """1-based rank among the queued tasks of the queue, in dequeue order; None if no longer waiting."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        WITH ranked AS (
          SELECT id, row_number() OVER (ORDER BY priority DESC, created_at ASC) AS rank
          FROM orphee_tasks t
          WHERE status = 'queued' AND queue_name = (SELECT queue_name FROM orphee_tasks WHERE id = %s)
        )
        SELECT rank FROM ranked WHERE id = %s
        """,
        (task_id, task_id),
      )
      row = await cur.fetchone()
  return int(row["rank"]) if row else None
