"""Before an account is erased, its figures are added to monthly totals that hold NO account
identifier, name, address, link or text: the general statistics do not go down when somebody leaves.

Every statement runs in the deletion's own transaction: if one fails, nothing is erased.
Dimensions are closed categories of the service (kind of video, language code, platform, quality,
kind of task): never anything a person typed.

Note: with very few accounts a monthly total may describe a single person."""

TIMEZONE = "Europe/Paris"
_USAGE_FIELDS = (
  "analyses_launched", "analyses_succeeded", "analyses_failed", "analyses_empty", "bonus_consumed",
  "contents_proposed", "contents_selected", "clips_generated", "minutes_analyzed", "gemini_input_tokens",
  "gemini_output_tokens", "gemini_thinking_tokens", "cost_estimate",
)


def _month(column: str) -> str:
  return f"date_trunc('month', ({column}) AT TIME ZONE '{TIMEZONE}')::date"


_USAGE = (
  f"INSERT INTO orphee_clipper_usage_archive AS a (period_start, period_end, {', '.join(_USAGE_FIELDS)}) "
  f"SELECT period_start, max(period_end), {', '.join(f'coalesce(sum({f}), 0)' for f in _USAGE_FIELDS)} "
  "FROM orphee_clipper_usage WHERE user_id = %(user)s GROUP BY period_start "
  f"ON CONFLICT (period_start) DO UPDATE SET {', '.join(f'{f} = a.{f} + EXCLUDED.{f}' for f in _USAGE_FIELDS)}")

_VERIFY = f"""
  INSERT INTO orphee_clipper_verify_archive AS a (month, prompt_version, evaluated, rejected, corrected)
  SELECT {_month('m.created_at')}, coalesce(s.prompt_version, ''), count(*),
    count(*) FILTER (WHERE m.verify_status = 'verify_rejected'),
    count(*) FILTER (WHERE m.verify_status = 'verified_corrected')
  FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
  WHERE s.user_id = %(user)s AND m.verify_status IN ('verified', 'verified_corrected', 'verify_rejected')
  GROUP BY 1, 2
  ON CONFLICT (month, prompt_version) DO UPDATE SET evaluated = a.evaluated + EXCLUDED.evaluated,
    rejected = a.rejected + EXCLUDED.rejected, corrected = a.corrected + EXCLUDED.corrected
"""

# Finished videos: kind, duration, and (renders) subtitles.
_RENDERS = f"""
  SELECT {_month('coalesce(r.finished_at, r.created_at)')} AS month,
    CASE WHEN r.moment_id IS NOT NULL THEN 'clip'
         WHEN s.scene -> 'components' @> '[{{"type": "ranked_list"}}]' THEN 'ranking' ELSE 'compilation' END AS kind,
    coalesce(r.duration_seconds, 0)::numeric AS seconds, r.language,
    EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(s.scene -> 'timeline', '[]'::jsonb)) c
            WHERE c ->> 'subtitles_enabled' = 'true') AS subtitled
  FROM orphee_montage_renders r LEFT JOIN orphee_montage_scenes s ON s.id = r.scene_id
  WHERE r.user_id = %(user)s AND r.status = 'done'
"""
_JOBS = f"""
  SELECT {_month('coalesce(finished_at, created_at)')} AS month, coalesce(duration_seconds, 0)::numeric AS seconds,
    coalesce(quality, requested_quality, '') AS quality
  FROM orphee_jobs WHERE user_id = %(user)s AND status = 'done'
"""
_MOMENT_JOIN = ("JOIN orphee_clipper_moments m ON m.id = {alias}.{column} "
                "JOIN orphee_clipper_sources s ON s.id = m.source_id WHERE s.user_id = %(user)s")


def _metric(metric: str, dimension: str, value: str, source: str, month: str = "month") -> str:
  """SELECT month, metric, dimension, value — grouped, empty results dropped."""
  return (f"SELECT {month}, '{metric}', {dimension}, sum({value}) FROM {source} GROUP BY 1, 3")


_METRICS = [
  _metric("videos", "kind", "1", f"({_RENDERS}) r"),
  _metric("video_seconds", "kind", "seconds", f"({_RENDERS}) r"),
  _metric("subtitled_videos", "coalesce(language, '')", "1", f"(SELECT * FROM ({_RENDERS}) x WHERE subtitled) r"),
  _metric("videos", "'download'", "1", f"({_JOBS}) j"),
  _metric("video_seconds", "'download'", "seconds", f"({_JOBS}) j"),
  _metric("downloads_by_quality", "quality", "1", f"({_JOBS}) j"),
  _metric("analyses_by_platform", "coalesce(platform, '')", "1",
          "orphee_clipper_sources WHERE user_id = %(user)s", _month("created_at")),
  _metric("analyzed_seconds", "coalesce(platform, '')", "greatest(requested_end_seconds - requested_start_seconds, 0)",
          "orphee_clipper_sources WHERE user_id = %(user)s AND (status = 'analyzed' OR credit_consumed_at IS NOT NULL)",
          _month("created_at")),
  _metric("credits_consumed", "''", "-credits",
          "orphee_credit_movements WHERE user_id = %(user)s AND action = 'analysis'", _month("created_at")),
  # Processing: how many tasks, and the time the successful ones took (average = seconds / done).
  _metric("tasks_done", "task_type", "1", "orphee_tasks WHERE user_id = %(user)s AND status = 'done'",
          _month("coalesce(finished_at, created_at)")),
  _metric("tasks_failed", "task_type", "1", "orphee_tasks WHERE user_id = %(user)s AND status = 'failed'",
          _month("coalesce(finished_at, created_at)")),
  _metric("task_seconds", "task_type", "extract(epoch FROM finished_at - started_at)::numeric",
          "orphee_tasks WHERE user_id = %(user)s AND status = 'done' AND started_at IS NOT NULL AND finished_at IS NOT NULL",
          _month("finished_at")),
  # AI costs and tokens outside the analyses (those are in the usage archive).
  _metric("transcription_cost", "'extract'", "coalesce(t.cost_estimate, 0)",
          "orphee_clipper_extract_transcripts t " + _MOMENT_JOIN.format(alias="t", column="moment_id"), _month("t.created_at")),
  _metric("transcribed_minutes", "'extract'", "coalesce(t.minutes_transcribed, 0)",
          "orphee_clipper_extract_transcripts t " + _MOMENT_JOIN.format(alias="t", column="moment_id"), _month("t.created_at")),
  _metric("translation_cost", "'content'", "coalesce(c.cost_estimate, 0)",
          "orphee_clipper_translations c " + _MOMENT_JOIN.format(alias="c", column="content_id"), _month("c.created_at")),
]
for _kind in ("input", "output", "thinking"):
  _METRICS.append(_metric(
    "translation_tokens", f"'{_kind}'", f"coalesce(c.{_kind}_tokens, 0)",
    "orphee_clipper_translations c " + _MOMENT_JOIN.format(alias="c", column="content_id"), _month("c.created_at")))
  _METRICS.append(_metric(
    "verify_tokens", f"'{_kind}'", f"coalesce(m.verify_{_kind}_tokens, 0)",
    "orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id WHERE s.user_id = %(user)s",
    _month("m.created_at")))
_EXTRACT_TRANSLATIONS = (
  "orphee_clipper_extract_translations x JOIN orphee_clipper_extract_transcripts t ON t.id = x.extract_transcript_id "
  + _MOMENT_JOIN.format(alias="t", column="moment_id"))
_METRICS.append(_metric("translation_cost", "'extract'", "coalesce(x.cost_estimate, 0)", _EXTRACT_TRANSLATIONS, _month("x.created_at")))
for _kind in ("input", "output", "thinking"):
  _METRICS.append(_metric("translation_tokens", f"'{_kind}'", f"coalesce(x.{_kind}_tokens, 0)", _EXTRACT_TRANSLATIONS,
                          _month("x.created_at")))


def _upsert(select: str) -> str:
  # Wrapped so that a total of zero writes no row.
  return ("INSERT INTO orphee_stats_archive AS a (month, metric, dimension, value) "
          f"SELECT * FROM ({select}) totals(month, metric, dimension, value) WHERE value <> 0 "
          "ON CONFLICT (month, metric, dimension) DO UPDATE SET value = a.value + EXCLUDED.value")


async def keep_statistics(conn, user_id: str) -> None:
  """`conn`: the deletion's transaction, BEFORE the account row is erased."""
  params = {"user": user_id}
  await conn.execute(_USAGE, params)
  await conn.execute(_VERIFY, params)
  # One statement per (metric, dimension) family: two selects feeding the same key never collide.
  for select in _METRICS:
    await conn.execute(_upsert(select), params)
