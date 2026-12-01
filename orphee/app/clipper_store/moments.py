"""Moments proposed for a source, their verification and thumbnails."""
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..config import DATABASE_URL
from .sources import _is_identifier


async def db_insert_moments(source_id: str, contents: list[dict], gemini_run_id: str | None = None) -> list[str]:
  """gemini_run_id: default for contents without their own c["gemini_run_id"]. In chunked mode each
  content carries the run of its slice."""
  if not contents:
    return []
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    ids = []
    async with conn.cursor() as cur:
      for c in contents:
        await cur.execute(
          """
          INSERT INTO orphee_clipper_moments (
            source_id, format, theme, segments, category,
            display_title, display_description,
            publish_title, publish_hook, publish_description, publish_hashtags,
            score, reason, monetizable, thumbnail_path, gemini_run_id,
            verify_status, verify_what_happens,
            verify_corrected_display_title, verify_corrected_display_description,
            verify_corrected_publish_title, verify_corrected_publish_hook,
            verify_corrected_publish_description, verify_corrected_publish_hashtags,
            verify_input_tokens, verify_output_tokens, verify_thinking_tokens, verify_model
          ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
          )
          RETURNING id
          """,
          (
            source_id, c["format"], c.get("theme"), Jsonb(c["segments"]), c["category"],
            c["display_title"], c["display_description"],
            c["publish_title"], c.get("publish_hook"), c.get("publish_description"), c.get("publish_hashtags", []),
            c.get("score"), c.get("reason"), c.get("monetizable", False), c.get("thumbnail_path"),
            c.get("gemini_run_id", gemini_run_id),
            c.get("verify_status", "unverified"), c.get("verify_what_happens"),
            c.get("verify_corrected_display_title"), c.get("verify_corrected_display_description"),
            c.get("verify_corrected_publish_title"), c.get("verify_corrected_publish_hook"),
            c.get("verify_corrected_publish_description"), c.get("verify_corrected_publish_hashtags"),
            c.get("verify_input_tokens"), c.get("verify_output_tokens"), c.get("verify_thinking_tokens"),
            c.get("verify_model"),
          ),
        )
        row = await cur.fetchone()
        ids.append(str(row["id"]))
    await conn.commit()
  return ids


async def db_update_moment_verify(
  moment_id: str, verify_status: str, what_happens: str | None,
  corrected_display_title: str | None, corrected_display_description: str | None,
  corrected_publish_title: str | None, corrected_publish_hook: str | None,
  corrected_publish_description: str | None, corrected_publish_hashtags: list[str] | None,
  input_tokens: int, output_tokens: int, thinking_tokens: int, model: str | None,
) -> None:
  """Updates the verify_* fields of a saved moment (retry of verify alone). The six corrected fields
  cover every proposed text, display_* and publish_*."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_clipper_moments SET
        verify_status = %s, verify_what_happens = %s,
        verify_corrected_display_title = %s, verify_corrected_display_description = %s,
        verify_corrected_publish_title = %s, verify_corrected_publish_hook = %s,
        verify_corrected_publish_description = %s, verify_corrected_publish_hashtags = %s,
        verify_input_tokens = %s, verify_output_tokens = %s, verify_thinking_tokens = %s, verify_model = %s,
        verified_at = now()
      WHERE id = %s
      """,
      (verify_status, what_happens,
       corrected_display_title, corrected_display_description,
       corrected_publish_title, corrected_publish_hook, corrected_publish_description, corrected_publish_hashtags,
       input_tokens, output_tokens, thinking_tokens, model, moment_id),
    )
    await conn.commit()


async def db_supersede_moments(source_id: str) -> None:
  """Marks active moments as superseded instead of deleting them: clip settings and renders stay
  attached to their original moment."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_clipper_moments SET superseded_at = now() WHERE source_id = %s AND superseded_at IS NULL",
      (source_id,),
    )
    await conn.commit()


async def db_get_moments(source_id: str, include_all: bool = False) -> list[dict]:
  """By default only active moments not rejected by verify. include_all=True returns every run and
  verification status (admin and history views)."""
  where = (
    "source_id = %s" if include_all
    else "source_id = %s AND superseded_at IS NULL AND verify_status != 'verify_rejected'"
  )
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"SELECT * FROM orphee_clipper_moments WHERE {where} ORDER BY score DESC NULLS LAST, created_at ASC",
        (source_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_get_rejected_moments(source_id: str) -> list[dict]:
  """Contents rejected by verify. Never hidden from the user: they are returned apart
  (`rejected_moments`) and can be selected like any other."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT * FROM orphee_clipper_moments
        WHERE source_id = %s AND superseded_at IS NULL AND verify_status = 'verify_rejected'
        ORDER BY score DESC NULLS LAST, created_at ASC
        """,
        (source_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_get_moment_with_owner(moment_id: str) -> Optional[dict]:
  """What serving a thumbnail needs: the owner (access check) and whether the source was purged."""
  if not _is_identifier(moment_id):
    return None
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT m.id, m.thumbnail_path, s.user_id, s.purged_at
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE m.id = %s
        """,
        (moment_id,),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_get_moment_for_transcription(moment_id: str) -> Optional[dict]:
  """What transcribing ONE extract needs: the moment's bounds in source time, and the local files and
  offset of its source.

  The bounds come from `segments` (a moment may have several): the range is [min start, max end],
  gaps between segments included."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT
          m.id AS moment_id, m.segments,
          s.id AS source_id, s.user_id, s.purged_at,
          s.proxy_path, s.audio_path, s.url, s.source_webpage_url, s.platform,
          s.requested_start_seconds, s.audio_language_used
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE m.id = %s
        """,
        (moment_id,),
      )
      row = await cur.fetchone()
  if row is None:
    return None
  result = dict(row)
  segments = result.pop("segments") or []
  result["start_seconds"] = min((s["start"] for s in segments), default=None)
  result["end_seconds"] = max((s["end"] for s in segments), default=None)
  return result


async def db_get_moment_for_montage(moment_id: str) -> Optional[dict]:
  """A moment with what a montage needs from its source: owner, URL and channel (credits, variables),
  local files, offset of the analysed range and audio language."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT m.*,
          s.user_id, s.url, s.source_webpage_url, s.platform, s.channel_id, s.channel_name,
          s.title AS source_title, s.raw_path, s.proxy_path, s.requested_start_seconds,
          s.requested_end_seconds, s.audio_language_used, s.purged_at
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE m.id = %s
        """,
        (moment_id,),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_set_moment_thumbnail(moment_id: str, thumbnail_path: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_clipper_moments SET thumbnail_path = %s WHERE id = %s",
      (thumbnail_path, moment_id),
    )
    await conn.commit()
