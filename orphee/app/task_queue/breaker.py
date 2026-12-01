"""Persistent circuit breakers, and one-time alert claims shared by all processes."""
from datetime import datetime, timezone
from typing import Optional
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL, PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD, PI_CIRCUIT_BREAKER_OPEN_SECONDS
from .common import TaskLease, _KEEPALIVE_KWARGS


async def circuit_breaker_record_failure(resource_name: str) -> dict:
  """Counts consecutive failures and opens the circuit at the threshold, or at once if the half-open
  probe failed. Returns the new state, with `just_opened` to decide on an alert."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES (%s) ON CONFLICT (resource_name) DO NOTHING",
        (resource_name,),
      )
      await cur.execute("SELECT * FROM orphee_circuit_breaker_state WHERE resource_name = %s FOR UPDATE", (resource_name,))
      row = await cur.fetchone()
      new_failures = row["consecutive_failures"] + 1
      was_open = row["state"] == "open"
      if row["state"] == "half_open" or new_failures >= PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD:
        await cur.execute(
          """
          UPDATE orphee_circuit_breaker_state SET
            state = 'open', consecutive_failures = %s, opened_at = now(), half_open_probe_task_id = NULL, updated_at = now()
          WHERE resource_name = %s RETURNING *
          """,
          (new_failures, resource_name),
        )
      else:
        await cur.execute(
          "UPDATE orphee_circuit_breaker_state SET consecutive_failures = %s, updated_at = now() "
          "WHERE resource_name = %s RETURNING *",
          (new_failures, resource_name),
        )
      updated = dict(await cur.fetchone())
    await conn.commit()
  updated["just_opened"] = updated["state"] == "open" and not was_open
  return updated


async def circuit_breaker_record_success(resource_name: str) -> None:
  """A success closes the circuit (notably after the probe) and resets the failure count."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      "INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES (%s) ON CONFLICT (resource_name) DO NOTHING",
      (resource_name,),
    )
    await conn.execute(
      "UPDATE orphee_circuit_breaker_state SET state = 'closed', consecutive_failures = 0, opened_at = NULL, "
      "half_open_probe_task_id = NULL, updated_at = now() WHERE resource_name = %s",
      (resource_name,),
    )
    await conn.commit()


async def circuit_breaker_may_proceed(resource_name: str, lease: TaskLease) -> bool:
  """True if this task may use the resource: circuit closed, or half-open and this task becomes the
  single probe (only one task can win the conditional UPDATE)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES (%s) ON CONFLICT (resource_name) DO NOTHING",
        (resource_name,),
      )
      await cur.execute("SELECT * FROM orphee_circuit_breaker_state WHERE resource_name = %s FOR UPDATE", (resource_name,))
      row = await cur.fetchone()

      if row["state"] == "closed":
        await conn.commit()
        return True

      if row["state"] == "open":
        elapsed = (datetime.now(timezone.utc) - row["opened_at"]).total_seconds() if row["opened_at"] else 0
        if elapsed < PI_CIRCUIT_BREAKER_OPEN_SECONDS:
          await conn.commit()
          return False
        # Delay over: half-open, and this task becomes the probe.
        await cur.execute(
          "UPDATE orphee_circuit_breaker_state SET state = 'half_open', half_open_probe_task_id = %s, updated_at = now() "
          "WHERE resource_name = %s AND state = 'open' RETURNING half_open_probe_task_id",
          (lease.task_id, resource_name),
        )
        won = await cur.fetchone()
        await conn.commit()
        # The column is a UUID and lease.task_id a string: str() is required to compare them.
        return bool(won) and str(won["half_open_probe_task_id"]) == lease.task_id

      # half-open: only the designated probe may pass.
      await conn.commit()
      return row["half_open_probe_task_id"] is not None and str(row["half_open_probe_task_id"]) == lease.task_id


async def get_circuit_breaker_state(resource_name: str) -> Optional[dict]:
  """Admin only."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_circuit_breaker_state WHERE resource_name = %s", (resource_name,))
      row = await cur.fetchone()
  return dict(row) if row else None


async def claim_alert(key: str) -> bool:
  """True for the first caller only: used for alerts sent once per period (the key names it).
  Kept with the breakers, whose table already stores when an alert left."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    cur = await conn.execute(
      "INSERT INTO orphee_circuit_breaker_state (resource_name, last_alert_at) VALUES (%s, now()) "
      "ON CONFLICT (resource_name) DO NOTHING RETURNING resource_name",
      (key,),
    )
    claimed = (await cur.fetchone()) is not None
    await conn.commit()
  return claimed


async def release_alert(key: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute("DELETE FROM orphee_circuit_breaker_state WHERE resource_name = %s", (key,))
    await conn.commit()


async def circuit_breaker_should_alert(resource_name: str, dedup_seconds: float) -> bool:
  """True if an admin alert must be sent now for this opening. Sets last_alert_at in the same
  statement, so two workers noticing the opening cannot both alert."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    cur = await conn.execute(
      """
      UPDATE orphee_circuit_breaker_state
      SET last_alert_at = now()
      WHERE resource_name = %(resource)s
        AND (last_alert_at IS NULL OR last_alert_at < now() - make_interval(secs => %(dedup)s))
      RETURNING resource_name
      """,
      {"resource": resource_name, "dedup": dedup_seconds},
    )
    sent = (await cur.fetchone()) is not None
    await conn.commit()
  return sent
