"""Every detection call, persisted per chunk as soon as it finishes so a retry never pays twice."""
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..config import DATABASE_URL
from .steps import _json_safe_row


async def db_insert_gemini_run(
  source_id: str, raw_text: str | None, contents_raw, input_tokens: int, output_tokens: int,
  thinking_tokens: int, gemini_model: str | None, prompt_version: str | None,
  thinking_level: str | None = None,
  chunk_index: int | None = None, chunk_start_seconds: float | None = None, chunk_end_seconds: float | None = None,
) -> str:
  """Returns the id of the run, linked to the moments it produces and kept on the source so that a retry
  without Gemini keeps the same link.

  thinking_level: the level actually used, None for the model's default.
  chunk_*: set in chunked mode (one call per slice), None in single mode."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      """
      INSERT INTO orphee_clipper_gemini_runs (
        source_id, raw_text, contents_raw, input_tokens, output_tokens, thinking_tokens,
        gemini_model, prompt_version, thinking_level, chunk_index, chunk_start_seconds, chunk_end_seconds
      ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
      RETURNING id
      """,
      (source_id, raw_text, Jsonb(contents_raw), input_tokens, output_tokens, thinking_tokens,
       gemini_model, prompt_version, thinking_level, chunk_index, chunk_start_seconds, chunk_end_seconds),
    )
    row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def db_get_gemini_runs(source_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_gemini_runs WHERE source_id = %s ORDER BY created_at ASC",
        (source_id,),
      )
      rows = await cur.fetchall()
  return [_json_safe_row(r) for r in rows]


async def db_start_gemini_chunk_run(
  source_id: str, chunk_index: int, attempt: int, chunk_start_seconds: float, chunk_end_seconds: float,
  gemini_model: str | None, prompt_version: str | None, thinking_level: str | None,
  audio_language: str | None = None,
) -> str:
  """Called by several slices in parallel: each call opens its own connection."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      """
      INSERT INTO orphee_clipper_gemini_runs (
        source_id, chunk_index, attempt, status, chunk_start_seconds, chunk_end_seconds,
        gemini_model, prompt_version, thinking_level, audio_language
      ) VALUES (%s, %s, %s, 'started', %s, %s, %s, %s, %s, %s)
      RETURNING id
      """,
      (source_id, chunk_index, attempt, chunk_start_seconds, chunk_end_seconds,
       gemini_model, prompt_version, thinking_level, audio_language),
    )
    row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def db_finish_gemini_chunk_run(
  run_id: str, raw_text: str | None, contents_raw, input_tokens: int, output_tokens: int, thinking_tokens: int,
  task_id: str | None = None, worker_id: str | None = None, lease_token: int | None = None,
) -> bool:
  """Fenced on the task's lease when `task_id` is given: a thread outliving its worker may finish its
  call after another worker took the task, and its late write must be dropped. Without `task_id` the
  write is unconditional. Returns whether it was applied."""
  fence_sql = (
    "AND EXISTS (SELECT 1 FROM orphee_tasks WHERE id = %(task_id)s AND locked_by = %(worker_id)s AND lease_token = %(lease_token)s)"
    if task_id is not None else ""
  )
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      f"""
      UPDATE orphee_clipper_gemini_runs SET
        status = 'done', raw_text = %(raw_text)s, contents_raw = %(contents_raw)s,
        input_tokens = %(input_tokens)s, output_tokens = %(output_tokens)s, thinking_tokens = %(thinking_tokens)s,
        finished_at = now()
      WHERE id = %(run_id)s {fence_sql}
      RETURNING id
      """,
      {
        "raw_text": raw_text, "contents_raw": Jsonb(contents_raw), "input_tokens": input_tokens,
        "output_tokens": output_tokens, "thinking_tokens": thinking_tokens, "run_id": run_id,
        "task_id": task_id, "worker_id": worker_id, "lease_token": lease_token,
      },
    )
    ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def db_fail_gemini_chunk_run(
  run_id: str, error: str,
  task_id: str | None = None, worker_id: str | None = None, lease_token: int | None = None,
) -> bool:
  """Same fencing as db_finish_gemini_chunk_run."""
  fence_sql = (
    "AND EXISTS (SELECT 1 FROM orphee_tasks WHERE id = %(task_id)s AND locked_by = %(worker_id)s AND lease_token = %(lease_token)s)"
    if task_id is not None else ""
  )
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      f"""
      UPDATE orphee_clipper_gemini_runs SET status = 'failed', error = %(error)s, finished_at = now()
      WHERE id = %(run_id)s {fence_sql}
      RETURNING id
      """,
      {"error": error, "run_id": run_id, "task_id": task_id, "worker_id": worker_id, "lease_token": lease_token},
    )
    ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def db_get_done_gemini_chunks(source_id: str) -> dict[int, dict]:
  """Slices already done for this source, whatever attempt produced them: a resume only calls Gemini
  for the others. If a slice has several 'done' rows, the latest wins."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT DISTINCT ON (chunk_index) *
        FROM orphee_clipper_gemini_runs
        WHERE source_id = %s AND chunk_index IS NOT NULL AND status = 'done'
        ORDER BY chunk_index, created_at DESC
        """,
        (source_id,),
      )
      rows = await cur.fetchall()
  return {r["chunk_index"]: dict(r) for r in rows}
