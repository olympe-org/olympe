"""Progress of each pipeline step, its warnings and its history."""
import uuid
from datetime import datetime
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..config import DATABASE_URL
from .memory import _blank_step, _now_iso
from .sources import ensure_source_in_memory, update_source


async def _update_step(source_id: str, step: str, **fields) -> None:
  source = await ensure_source_in_memory(source_id)
  if source is None:
    return
  steps = dict(source.get("steps") or {})
  current = dict(steps.get(step) or _blank_step())
  current.update(fields)
  steps[step] = current
  await update_source(source_id, steps=Jsonb(steps))

  # History per attempt, for admins: `steps` stays the only resume logic, and this table keeps what
  # each attempt overwrites there.
  await db_record_step_history(
    source_id, step, source.get("current_attempt") or 1,
    current.get("status") or "running", current.get("started_at"), current.get("finished_at"),
    current.get("error_code"), current.get("message"),
  )


async def db_record_step_history(
  source_id: str, step: str, attempt: int, status: str,
  started_at: Optional[str], finished_at: Optional[str],
  error_code: Optional[str], message: Optional[str],
) -> None:
  """UPSERT on (source_id, step, attempt): step_start creates the row and the other calls complete it."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_step_history
        (source_id, step, attempt, status, started_at, finished_at, error_code, message)
      VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
      ON CONFLICT (source_id, step, attempt) DO UPDATE SET
        status = EXCLUDED.status, started_at = EXCLUDED.started_at, finished_at = EXCLUDED.finished_at,
        error_code = EXCLUDED.error_code, message = EXCLUDED.message
      """,
      (source_id, step, attempt, status, started_at, finished_at, error_code, message),
    )
    await conn.commit()


def _json_safe_row(row: dict) -> dict:
  """Converts the UUID and datetime columns of a row into JSON-safe values for the live stream."""
  safe = dict(row)
  for key, value in safe.items():
    if isinstance(value, uuid.UUID):
      safe[key] = str(value)
    elif isinstance(value, datetime):
      safe[key] = value.isoformat()
  return safe


async def db_get_step_history(source_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_step_history WHERE source_id = %s ORDER BY attempt, step",
        (source_id,),
      )
      rows = await cur.fetchall()
  return [_json_safe_row(r) for r in rows]


async def step_start(source_id: str, step: str) -> None:
  await _update_step(source_id, step, status="running", started_at=_now_iso(), finished_at=None, error_code=None, message=None)


async def step_done(source_id: str, step: str, message: Optional[str] = None) -> None:
  await _update_step(source_id, step, status="done", finished_at=_now_iso(), message=message)


async def step_skipped(source_id: str, step: str, message: Optional[str] = None) -> None:
  now = _now_iso()
  await _update_step(source_id, step, status="skipped", started_at=now, finished_at=now, message=message)


async def step_failed(source_id: str, step: str, error_code: str, message: str) -> None:
  await _update_step(source_id, step, status="failed", finished_at=_now_iso(), error_code=error_code, message=message)


async def step_progress(source_id: str, step: str, key: str) -> None:
  """Timestamp of a sub-phase of a step, kept in steps[step].progress: unlike `message`, it cannot be
  overwritten before the live stream polls it."""
  source = await ensure_source_in_memory(source_id)
  if source is None:
    return
  steps = dict(source.get("steps") or {})
  current = dict(steps.get(step) or _blank_step())
  progress = dict(current.get("progress") or {})
  progress[key] = _now_iso()
  current["progress"] = progress
  steps[step] = current
  await update_source(source_id, steps=Jsonb(steps))


async def add_warning(source_id: str, message: str) -> None:
  source = await ensure_source_in_memory(source_id)
  if source is None:
    return
  warnings = list(source.get("warnings") or [])
  if message not in warnings:
    warnings.append(message)
  await update_source(source_id, warnings=Jsonb(warnings))
