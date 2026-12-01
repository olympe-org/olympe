"""Analysed videos (orphee_clipper_sources): creation, lookup, updates and startup recovery."""
import uuid
from datetime import datetime, timezone
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..config import DATABASE_URL
from .credits import db_record_failure
from .memory import ACTIVE_STATUSES, ALL_STEPS, FAILED, PENDING, _blank_step, _put, _sources, update_source_memory


async def ensure_source_in_memory(source_id: str) -> Optional[dict]:
  """Loads a source that is not in memory (after a restart, for instance) from the database, which is
  the source of truth."""
  source = _sources.get(source_id)
  if source:
    return source
  row = await db_get_source(source_id)
  if not row:
    return None
  row["source_id"] = str(row["id"])
  row["user_id"] = str(row["user_id"])
  # Database rows hold datetime values; the in-memory copy must stay JSON-serialisable for the live stream.
  for key, value in row.items():
    if isinstance(value, datetime):
      row[key] = value.isoformat()
  _put(row)
  return row


async def update_source(source_id: str, **kwargs) -> None:
  """Updates both the in-memory copy and the database, which must stay the source of truth because an
  analysis spans many asynchronous steps."""
  # Jsonb(...) is a psycopg adapter, not a serialisable value: memory keeps the plain value it wraps.
  memory_fields = {k: (v.obj if isinstance(v, Jsonb) else v) for k, v in kwargs.items()}
  update_source_memory(source_id, **memory_fields)

  db_fields = {k: v for k, v in kwargs.items() if k != "updated_at"}
  if not db_fields:
    return

  set_clause = ", ".join(f"{k} = %s" for k in db_fields)
  values = list(db_fields.values()) + [source_id]
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(f"UPDATE orphee_clipper_sources SET {set_clause} WHERE id = %s", values)
    await conn.commit()


async def create_source(
  user_id: str, url: str, source_webpage_url: str, platform: str,
  title: Optional[str], duration_seconds: Optional[int], thumbnail_url: Optional[str],
  channel_id: Optional[str], channel_name: Optional[str],
  requested_start_seconds: Optional[float], requested_end_seconds: Optional[float],
  transcribe: bool = True, project_id: Optional[str] = None, analysis_credits: Optional[int] = None,
) -> dict:
  source_id = str(uuid.uuid4())
  now = datetime.now(timezone.utc).isoformat()
  steps = {step: _blank_step() for step in ALL_STEPS}

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_sources (
        id, user_id, url, source_webpage_url, platform, channel_id, channel_name,
        title, duration_seconds, thumbnail_url, requested_start_seconds, requested_end_seconds,
        status, transcribe, steps, project_id, analysis_credits
      ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s)
      """,
      (source_id, user_id, url, source_webpage_url, platform, channel_id, channel_name,
       title, duration_seconds, thumbnail_url, requested_start_seconds, requested_end_seconds,
       transcribe, Jsonb(steps), project_id, analysis_credits),
    )
    await conn.commit()


  source = {
    "source_id": source_id,
    "user_id": user_id,
    "url": url,
    "platform": platform,
    "title": title,
    "duration_seconds": duration_seconds,
    "requested_start_seconds": requested_start_seconds,
    "requested_end_seconds": requested_end_seconds,
    "analysis_credits": analysis_credits,
    "status": PENDING,
    "transcribe": transcribe,
    "steps": steps,
    "warnings": [],
    "message": None,
    "error": None,
    "created_at": now,
    "updated_at": now,
  }
  _put(source)
  return source


def _is_identifier(value) -> bool:
  """False for "undefined" and the like, taken from an address: not found, not a database error."""
  try:
    uuid.UUID(str(value))
    return True
  except ValueError:
    return False


async def db_get_source(source_id: str) -> Optional[dict]:
  """None for an unknown source, and for something that is not an identifier at all."""
  if not _is_identifier(source_id):
    return None
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_clipper_sources WHERE id = %s", (source_id,))
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_get_source_json_safe(source_id: str) -> Optional[dict]:
  """Like db_get_source but read from the database on every call and converted to JSON-safe values. The
  pipeline runs in the worker process, so the API's memory cache cannot be trusted for the live stream."""
  row = await db_get_source(source_id)
  if not row:
    return None
  row["source_id"] = str(row["id"])
  row["user_id"] = str(row["user_id"])
  for key, value in row.items():
    if isinstance(value, datetime):
      row[key] = value.isoformat()
  return row


async def db_get_active_source_for_user(user_id: str) -> Optional[dict]:
  """The user's active analysis, read from the database since the pipeline runs in another process."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_sources WHERE user_id = %s AND status = ANY(%s) "
        "ORDER BY created_at DESC LIMIT 1",
        (user_id, list(ACTIVE_STATUSES)),
      )
      row = await cur.fetchone()
  if not row:
    return None
  row["source_id"] = str(row["id"])
  return row


async def db_list_active_sources() -> list[dict]:
  """Sources left in a non final status, used for recovery at startup."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_sources WHERE status IN ('pending','downloading','analyzing')"
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_recover_interrupted_sources() -> int:
  """Marks sources left active as FAILED, like job_store.db_recover_interrupted_jobs. No credit to give
  back: nothing is debited before a success."""
  active = await db_list_active_sources()
  for source in active:
    await update_source(
      str(source["id"]), status=FAILED, error="Le traitement a été interrompu, relance-le.",
      error_code="INTERNAL",
    )
    await db_record_failure(str(source["user_id"]))
  return len(active)
