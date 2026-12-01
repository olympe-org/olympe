"""The AI billing kill switch and the global log of real AI costs."""
from datetime import datetime
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL


async def db_is_billing_kill_switch_active() -> bool:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT billing_kill_switch_active FROM orphee_metrics LIMIT 1")
      row = await cur.fetchone()
  return bool(row and row.get("billing_kill_switch_active"))


async def db_activate_billing_kill_switch(reason: str) -> bool:
  """Opens the breaker. True only for the call that opens it: the first trigger keeps its reason
  and its date, and it is the one the admins are mailed about."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      """
      UPDATE orphee_metrics SET
        billing_kill_switch_active = TRUE,
        billing_kill_switch_reason = %s,
        billing_kill_switch_opened_at = now()
      WHERE billing_kill_switch_active IS NOT TRUE
      RETURNING billing_kill_switch_active
      """,
      (reason,),
    )
    opened = (await cur.fetchone()) is not None
    await conn.commit()
  return opened


async def db_rearm_billing_kill_switch(admin_user_id: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_metrics SET
        billing_kill_switch_active = FALSE,
        billing_kill_switch_reason = NULL,
        billing_kill_switch_opened_at = NULL,
        billing_kill_switch_rearmed_by = %s,
        billing_kill_switch_rearmed_at = now()
      """,
      (admin_user_id,),
    )
    await conn.commit()


async def db_get_billing_kill_switch_state() -> dict:
  """Full details, for the admin view only."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT billing_kill_switch_active, billing_kill_switch_reason, billing_kill_switch_opened_at, "
        "billing_kill_switch_rearmed_by, billing_kill_switch_rearmed_at FROM orphee_metrics LIMIT 1",
      )
      row = await cur.fetchone()
  return dict(row) if row else {}


async def db_log_global_cost(source: str, usd_amount: float) -> None:
  if usd_amount <= 0:
    return
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_global_cost_log (source, usd_amount) VALUES (%s, %s)", (source, usd_amount),
    )
    await conn.commit()


async def db_get_global_cost_since(since: datetime) -> float:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT coalesce(sum(usd_amount), 0) AS total FROM orphee_global_cost_log WHERE occurred_at >= %s", (since,))
      row = await cur.fetchone()
  return float(row["total"])
