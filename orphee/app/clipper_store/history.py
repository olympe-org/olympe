"""A user's analysis history."""
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL


# "With clips" = at least one finished render of one of the analysis' moments.
_HAS_CLIPS = ("EXISTS (SELECT 1 FROM orphee_montage_renders r JOIN orphee_clipper_moments rm ON rm.id = r.moment_id "
              "WHERE rm.source_id = s.id AND r.status = 'done')")


def _clips_filter(clips: Optional[str]) -> str:
  return {"with": f" AND {_HAS_CLIPS}", "without": f" AND NOT {_HAS_CLIPS}"}.get(clips or "", "")


async def db_list_history(user_id: str, limit: int = 20, offset: int = 0, clips: Optional[str] = None) -> list[dict]:
  """One page of an account's history (own or, for an admin, another one's): one row per source, with
  its number of contents and the thumbnail of the best one."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT
          s.id, s.url, s.title, s.platform, s.status, s.created_at, s.purged_at, s.restore_requested_at,
          s.transcribe, s.warnings, s.requested_start_seconds, s.requested_end_seconds,
          s.prompt_version, s.gemini_model, s.gemini_input_tokens, s.gemini_output_tokens,
          s.gemini_thinking_tokens, s.cost_estimate, s.error_code,
          s.channel_name, s.duration_seconds, s.last_accessed_at, s.updated_at,
          COUNT(m.id) AS contents_count,
          COUNT(m.id) FILTER (WHERE m.superseded_at IS NULL AND m.verify_status != 'verify_rejected') AS moments_count,
          ARRAY_AGG(m.score ORDER BY m.score DESC NULLS LAST)
            FILTER (WHERE m.superseded_at IS NULL AND m.verify_status != 'verify_rejected' AND m.score IS NOT NULL) AS moment_scores,
          (SELECT count(*) FROM orphee_montage_renders r JOIN orphee_clipper_moments rm ON rm.id = r.moment_id
             WHERE rm.source_id = s.id AND r.status = 'done') AS clips_count,
          (ARRAY_AGG(m.id ORDER BY m.score DESC NULLS LAST))[1] AS top_moment_id,
          (ARRAY_AGG(m.thumbnail_path ORDER BY m.score DESC NULLS LAST))[1] AS top_thumbnail_path
        FROM orphee_clipper_sources s
        LEFT JOIN orphee_clipper_moments m ON m.source_id = s.id
        WHERE s.user_id = %s{clips_filter}
        GROUP BY s.id
        ORDER BY s.created_at DESC
        LIMIT %s OFFSET %s
        """.replace("{clips_filter}", _clips_filter(clips)),
        (user_id, limit, offset),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_count_history(user_id: str, clips: Optional[str] = None) -> int:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT COUNT(*) AS n FROM orphee_clipper_sources s WHERE s.user_id = %s" + _clips_filter(clips), (user_id,))
      row = await cur.fetchone()
  return row["n"] if row else 0
