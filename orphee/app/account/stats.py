"""Statistics of an account, all computed from stored rows. Nothing is estimated: a value that cannot
be computed (an average over nothing) is null.

- a CLIP is a finished render of a clipper moment; a MONTAGE any other finished render, a "ranking"
  when its scene has a ranked list, else a "compilation";
- "videos created" = clips + montages + downloads finished, whether their file is still there or not;
- the period filters on the date the video or the analysis was finished (the creation date for the
  rows of before that date was recorded)."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .. import pg

TIMEZONE = "Europe/Paris"
PERIOD_DAYS = {"all": None, "30d": 30}

_RENDERS = """
  SELECT r.id, r.moment_id, r.duration_seconds::float8 AS duration, r.pinned_at, r.language, r.file_state, r.file_size_bytes,
         coalesce(r.finished_at, r.created_at) AS at,
         coalesce(s.scene -> 'components' @> '[{"type": "ranked_list"}]', false) AS ranking,
         EXISTS (SELECT 1 FROM jsonb_array_elements(s.scene -> 'timeline') c
                 WHERE c ->> 'subtitles_enabled' = 'true') AS subtitled
  FROM orphee_montage_renders r JOIN orphee_montage_scenes s ON s.id = r.scene_id
  WHERE r.user_id = %(user)s AND r.status = 'done'
"""
_JOBS = """
  SELECT id, pinned_at, file_state, file_size_bytes, coalesce(finished_at, created_at) AS at
  FROM orphee_jobs WHERE user_id = %(user)s AND status = 'done'
"""
# An analysis that succeeded: it has moments, or consumed a credit.
_ANALYSES = """
  SELECT s.id, (s.requested_end_seconds - s.requested_start_seconds)::float8 AS seconds,
         coalesce(s.finished_at, s.created_at) AS at
  FROM orphee_clipper_sources s
  WHERE s.user_id = %(user)s AND (s.status = 'analyzed' OR s.credit_consumed_at IS NOT NULL)
"""
_SINCE = "(%(since)s::timestamptz IS NULL OR x.at >= %(since)s::timestamptz)"


async def summary(user_id: str, period: str, now: datetime) -> dict:
  days = PERIOD_DAYS[period]
  params = {"user": user_id, "since": now - timedelta(days=days) if days else None}
  renders = await pg.fetch_one(f"""
    SELECT count(*) FILTER (WHERE x.moment_id IS NOT NULL)::int AS clips,
      count(*) FILTER (WHERE x.moment_id IS NULL AND x.ranking)::int AS rankings,
      count(*) FILTER (WHERE x.moment_id IS NULL AND NOT x.ranking)::int AS compilations,
      count(*) FILTER (WHERE x.pinned_at IS NOT NULL)::int AS pinned,
      sum(x.duration) FILTER (WHERE x.moment_id IS NOT NULL) AS clip_seconds,
      avg(x.duration) FILTER (WHERE x.moment_id IS NOT NULL) AS clip_average,
      count(*) FILTER (WHERE x.moment_id IS NOT NULL AND x.subtitled)::int AS subtitled,
      count(DISTINCT x.language) FILTER (WHERE x.moment_id IS NOT NULL AND x.subtitled)::int AS languages
    FROM ({_RENDERS}) x WHERE {_SINCE}""", params)
  jobs = await pg.fetch_one(f"""
    SELECT count(*)::int AS n, count(*) FILTER (WHERE x.pinned_at IS NOT NULL)::int AS pinned
    FROM ({_JOBS}) x WHERE {_SINCE}""", params)
  analyses = await pg.fetch_one(f"""
    SELECT count(*)::int AS n, sum(x.seconds) AS seconds,
      coalesce(sum((SELECT count(*) FROM orphee_clipper_moments m
                    WHERE m.source_id = x.id AND m.superseded_at IS NULL AND m.verify_status != 'verify_rejected')), 0)::int AS moments
    FROM ({_ANALYSES}) x WHERE {_SINCE}""", params)
  credits = await pg.fetch_one(
    "SELECT coalesce(-sum(x.credits), 0)::int AS used FROM (SELECT credits, created_at AS at FROM orphee_credit_movements "
    f"WHERE user_id = %(user)s AND action = 'analysis') x WHERE {_SINCE}", params)
  # The storage is what is on the server NOW, whatever the period.
  storage = await pg.fetch_one(f"""
    SELECT
      (SELECT coalesce(sum(x.file_size_bytes), 0) FROM ({_RENDERS}) x WHERE x.file_state = 'available' AND x.moment_id IS NOT NULL)::bigint AS clips,
      (SELECT coalesce(sum(x.file_size_bytes), 0) FROM ({_RENDERS}) x WHERE x.file_state = 'available' AND x.moment_id IS NULL)::bigint AS montages,
      (SELECT coalesce(sum(x.file_size_bytes), 0) FROM ({_JOBS}) x WHERE x.file_state = 'available')::bigint AS downloads""",
    {"user": user_id})
  montages = renders["compilations"] + renders["rankings"]
  return {
    "period": period,
    "videos_created": {"total": renders["clips"] + montages + jobs["n"], "pinned": renders["pinned"] + jobs["pinned"]},
    "clips_ai": {"clips": renders["clips"], "moments_found": analyses["moments"]},
    "montages": {"total": montages, "compilations": renders["compilations"], "rankings": renders["rankings"]},
    "downloads": {"total": jobs["n"]},
    "analyses": {"count": analyses["n"], "analyzed_seconds": analyses["seconds"] or 0},
    "clips_duration": {"total_seconds": renders["clip_seconds"] or 0, "average_seconds": renders["clip_average"]},
    "credits_used": credits["used"],
    "subtitles": {"clips": renders["subtitled"], "languages": renders["languages"]},
    "storage": {"clips_bytes": storage["clips"], "montages_bytes": storage["montages"], "downloads_bytes": storage["downloads"]},
  }


def fill_days(rows: list[dict], today: date, days: int) -> list[dict]:
  """One entry per day, oldest first, zeros included."""
  found = {(r["day"], r["kind"]): r["n"] for r in rows}
  series = []
  for back in range(days - 1, -1, -1):
    day = today - timedelta(days=back)
    series.append({"date": day.isoformat(), **{k: found.get((day, k), 0) for k in ("clips", "montages", "downloads", "analyses")}})
  return series


async def activity(user_id: str, days: int, now: datetime) -> list[dict]:
  today = now.astimezone(ZoneInfo(TIMEZONE)).date()
  rows = await pg.fetch_all(f"""
    SELECT (x.at AT TIME ZONE '{TIMEZONE}')::date AS day, x.kind, count(*)::int AS n FROM (
      SELECT at, CASE WHEN moment_id IS NOT NULL THEN 'clips' ELSE 'montages' END AS kind FROM ({_RENDERS}) r
      UNION ALL SELECT at, 'downloads' FROM ({_JOBS}) j
      UNION ALL SELECT at, 'analyses' FROM ({_ANALYSES}) a
    ) x WHERE (x.at AT TIME ZONE '{TIMEZONE}')::date > %(first)s GROUP BY 1, 2""",
    {"user": user_id, "first": today - timedelta(days=days)})
  return fill_days(rows, today, days)
