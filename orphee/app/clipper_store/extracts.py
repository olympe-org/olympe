"""Word-level transcripts of single extracts, used for subtitles."""
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..config import DATABASE_URL


async def db_get_extract_transcript(
  moment_id: str, start_seconds: float, end_seconds: float, subtitle_language: Optional[str], transcribe_model: str,
) -> Optional[dict]:
  """Exact cache: same moment, range, target language and model. coalesce(..., '') matches the unique
  index (NULL = original language)."""
  start_seconds, end_seconds = round(float(start_seconds), 3), round(float(end_seconds), 3)  # NUMERIC(.., 3)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT * FROM orphee_clipper_extract_transcripts
        WHERE moment_id = %s AND start_seconds = %s AND end_seconds = %s
          AND coalesce(subtitle_language, '') = coalesce(%s, '') AND transcribe_model = %s
        """,
        (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_create_extract_transcript_pending(
  moment_id: str, start_seconds: float, end_seconds: float, subtitle_language: Optional[str], transcribe_model: str,
) -> str:
  """Writes the 'pending' row BEFORE calling Whisper, so that an interrupted call stays visible as
  possibly billed. Idempotent on the cache key: an existing row is returned whatever its status, and
  the caller checks it before calling Whisper."""
  start_seconds, end_seconds = round(float(start_seconds), 3), round(float(end_seconds), 3)  # NUMERIC(.., 3)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        INSERT INTO orphee_clipper_extract_transcripts
          (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model, status)
        VALUES (%s, %s, %s, %s, %s, 'pending')
        ON CONFLICT (moment_id, start_seconds, end_seconds, (coalesce(subtitle_language, '')), transcribe_model)
        DO UPDATE SET status = orphee_clipper_extract_transcripts.status
        RETURNING id
        """,
        (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model),
      )
      row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def db_finish_extract_transcript(
  extract_transcript_id: str, words: list[dict], minutes_transcribed: float, cost_estimate: float,
) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_clipper_extract_transcripts SET
        status = 'done', words = %s, minutes_transcribed = %s, cost_estimate = %s, finished_at = now()
      WHERE id = %s
      """,
      (Jsonb(words), minutes_transcribed, cost_estimate, extract_transcript_id),
    )
    await conn.commit()


async def db_fail_extract_transcript(extract_transcript_id: str, error: str, error_code: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_clipper_extract_transcripts SET status = 'failed', error = %s, error_code = %s, finished_at = now() "
      "WHERE id = %s",
      (error, error_code, extract_transcript_id),
    )
    await conn.commit()


async def db_get_extract_transcripts_for_source(source_id: str) -> list[dict]:
  """Admin only (includes costs); never sent to users as is."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT t.* FROM orphee_clipper_extract_transcripts t
        JOIN orphee_clipper_moments m ON m.id = t.moment_id
        WHERE m.source_id = %s ORDER BY t.created_at DESC
        """,
        (source_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]
