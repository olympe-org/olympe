"""Usage, cost and verification statistics for the administration."""
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from ..config import DATABASE_URL
from .credits import current_period


_STATS_FIELDS = (
  "analyses_launched", "analyses_succeeded", "analyses_failed", "analyses_empty",
  "bonus_consumed", "contents_proposed", "contents_selected", "clips_generated",
  "minutes_analyzed", "gemini_input_tokens", "gemini_output_tokens", "gemini_thinking_tokens",
  "cost_estimate",
)


# Every account's usage, the erased ones included (their anonymous monthly totals).
_ALL_USAGE = (f"(SELECT period_start, {', '.join(_STATS_FIELDS)} FROM orphee_clipper_usage "
              f"UNION ALL SELECT period_start, {', '.join(_STATS_FIELDS)} FROM orphee_clipper_usage_archive)")


def _verify_archive_filter(current_period_only: bool) -> tuple[str, list]:
  if not current_period_only:
    return "true", []
  start, end = current_period()
  return "month >= %s AND month < %s", [start, end]


async def db_get_usage_stats(user_id: str, current_period_only: bool) -> dict:
  """Totals of one account, for the current period or all time. Admin only: includes tokens and costs."""
  sums = ", ".join(f"COALESCE(SUM({f}), 0) AS {f}" for f in _STATS_FIELDS)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if current_period_only:
        period_start, _ = current_period()
        await cur.execute(
          f"SELECT {sums} FROM orphee_clipper_usage WHERE user_id = %s AND period_start = %s",
          (user_id, period_start),
        )
      else:
        await cur.execute(f"SELECT {sums} FROM orphee_clipper_usage WHERE user_id = %s", (user_id,))
      row = await cur.fetchone()

  stats = dict(row) if row else {f: 0 for f in _STATS_FIELDS}
  stats["minutes_analyzed"] = float(stats["minutes_analyzed"])
  stats["cost_estimate"] = float(stats["cost_estimate"])
  return stats


async def db_get_global_usage_stats(current_period_only: bool) -> dict:
  """The same totals for all accounts."""
  sums = ", ".join(f"COALESCE(SUM({f}), 0) AS {f}" for f in _STATS_FIELDS)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if current_period_only:
        period_start, _ = current_period()
        await cur.execute(f"SELECT {sums} FROM {_ALL_USAGE} u WHERE period_start = %s", (period_start,))
      else:
        await cur.execute(f"SELECT {sums} FROM {_ALL_USAGE} u")
      row = await cur.fetchone()

  stats = dict(row) if row else {f: 0 for f in _STATS_FIELDS}
  stats["minutes_analyzed"] = float(stats["minutes_analyzed"])
  stats["cost_estimate"] = float(stats["cost_estimate"])
  return stats


def _verify_rate(rejected: int, corrected: int, evaluated: int) -> dict:
  return {
    "evaluated": evaluated, "rejected": rejected, "corrected": corrected,
    "rejection_rate": (rejected / evaluated) if evaluated else None,
    "correction_rate": (corrected / evaluated) if evaluated else None,
  }


async def db_get_verify_stats(user_id: Optional[str], current_period_only: bool) -> dict:
  """Rejection and correction rates of verify, computed from the moments themselves (a forced verify
  retry has no hook to update a counter).

  `evaluated` excludes 'unverified' so that runs without verify do not dilute the rates.
  user_id=None: all accounts."""
  where = ["m.verify_status IN ('verified', 'verified_corrected', 'verify_rejected')"]
  params: list = []
  if user_id is not None:
    where.append("s.user_id = %s")
    params.append(user_id)
  if current_period_only:
    period_start, period_end = current_period()
    where.append("m.created_at >= %s AND m.created_at < %s")
    params.extend([period_start, period_end])
  where_sql = " AND ".join(where)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"""
        SELECT
          COUNT(*) AS evaluated,
          COUNT(*) FILTER (WHERE m.verify_status = 'verify_rejected')   AS rejected,
          COUNT(*) FILTER (WHERE m.verify_status = 'verified_corrected') AS corrected
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE {where_sql}
        """,
        params,
      )
      row = dict(await cur.fetchone())
      if user_id is None:                         # the global view also counts the erased accounts
        archived, archived_params = _verify_archive_filter(current_period_only)
        await cur.execute(
          "SELECT coalesce(sum(evaluated), 0)::bigint AS evaluated, coalesce(sum(rejected), 0)::bigint AS rejected, "
          f"coalesce(sum(corrected), 0)::bigint AS corrected FROM orphee_clipper_verify_archive WHERE {archived}",
          archived_params)
        old = await cur.fetchone()
        row = {k: (row[k] or 0) + old[k] for k in ("evaluated", "rejected", "corrected")}

  return _verify_rate(row["rejected"] or 0, row["corrected"] or 0, row["evaluated"] or 0)


async def db_get_verify_stats_by_prompt_version(current_period_only: bool) -> list[dict]:
  """The same breakdown per prompt version, to compare detection quality between versions."""
  where = ["m.verify_status IN ('verified', 'verified_corrected', 'verify_rejected')"]
  params: list = []
  if current_period_only:
    period_start, period_end = current_period()
    where.append("m.created_at >= %s AND m.created_at < %s")
    params.extend([period_start, period_end])
  where_sql = " AND ".join(where)
  archived, archived_params = _verify_archive_filter(current_period_only)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"""
        SELECT prompt_version, sum(evaluated)::bigint AS evaluated, sum(rejected)::bigint AS rejected,
               sum(corrected)::bigint AS corrected
        FROM (
          SELECT s.prompt_version,
            COUNT(*) AS evaluated,
            COUNT(*) FILTER (WHERE m.verify_status = 'verify_rejected')    AS rejected,
            COUNT(*) FILTER (WHERE m.verify_status = 'verified_corrected') AS corrected
          FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
          WHERE {where_sql}
          GROUP BY s.prompt_version
          UNION ALL
          SELECT nullif(prompt_version, ''), evaluated, rejected, corrected
          FROM orphee_clipper_verify_archive WHERE {archived}
        ) both_sources
        GROUP BY prompt_version
        ORDER BY prompt_version
        """,
        params + archived_params,
      )
      rows = await cur.fetchall()

  return [
    {"prompt_version": r["prompt_version"], **_verify_rate(r["rejected"] or 0, r["corrected"] or 0, r["evaluated"] or 0)}
    for r in rows
  ]


async def db_rank_users_by_cost(current_period_only: bool, limit: int = 20) -> list[dict]:
  """Accounts ranked by cost."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if current_period_only:
        period_start, _ = current_period()
        await cur.execute(
          """
          SELECT u.id AS user_id, u.username, cu.cost_estimate, cu.analyses_succeeded
          FROM orphee_clipper_usage cu JOIN orphee_users u ON u.id = cu.user_id
          WHERE cu.period_start = %s
          ORDER BY cu.cost_estimate DESC LIMIT %s
          """,
          (period_start, limit),
        )
      else:
        await cur.execute(
          """
          SELECT u.id AS user_id, u.username, SUM(cu.cost_estimate) AS cost_estimate,
                 SUM(cu.analyses_succeeded) AS analyses_succeeded
          FROM orphee_clipper_usage cu JOIN orphee_users u ON u.id = cu.user_id
          GROUP BY u.id, u.username
          ORDER BY cost_estimate DESC LIMIT %s
          """,
          (limit,),
        )
      rows = await cur.fetchall()
  return [{**dict(r), "user_id": str(r["user_id"]), "cost_estimate": float(r["cost_estimate"])} for r in rows]


async def db_list_sources_for_user(user_id: str, limit: int = 20, offset: int = 0) -> list[dict]:
  """An account's latest analyses."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT id, url, title, status, created_at, requested_start_seconds, requested_end_seconds,
               prompt_version, gemini_model, gemini_input_tokens, gemini_output_tokens,
               gemini_thinking_tokens, cost_estimate, error_code
        FROM orphee_clipper_sources
        WHERE user_id = %s
        ORDER BY created_at DESC
        LIMIT %s OFFSET %s
        """,
        (user_id, limit, offset),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]
