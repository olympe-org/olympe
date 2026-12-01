"""JSON views of an analysis: source, moments, history and file availability. Never exposes costs to users."""
from datetime import datetime, timedelta
from typing import Optional
from . import clipper_store, task_queue
from . import media_tokens
from .videos import extras as video_extras
from .storage import retention
from .services.platform import timestamped_link
from .services.moment_texts import effective_texts
from .services.pricing import estimate_verify_cost


FILES_PREPARING_MESSAGE = "Préparation de la vidéo..."
FILES_EXPIRED_MESSAGE = "La vidéo n'est plus gardée sur le serveur : elle sera préparée à nouveau à ta prochaine ouverture."


def _files_view(row: dict) -> dict:
  state = retention.source_files_state(row)
  return {
    "files_available": state == "ready",
    "files_state": state,
    "files_message": {"preparing": FILES_PREPARING_MESSAGE, "expired": FILES_EXPIRED_MESSAGE}.get(state),
  }


def _gemini_run_view(run: dict) -> dict:
  return {
    "chunk_index": run.get("chunk_index"), "attempt": run.get("attempt"), "status": run["status"],
    "gemini_model": run.get("gemini_model"), "prompt_version": run.get("prompt_version"),
    "thinking_level": run.get("thinking_level"),
    "input_tokens": run.get("input_tokens"), "output_tokens": run.get("output_tokens"),
    "thinking_tokens": run.get("thinking_tokens"),
    "created_at": run.get("created_at"), "finished_at": run.get("finished_at"),
    "error": run.get("error"),
    # 'started' without 'done' or 'failed' is a call whose answer never arrived (process killed): it may
    # have been billed without appearing in our tokens and costs.
    "maybe_billed_no_response": run["status"] == "started",
  }


async def _add_prepared_languages(view: dict, source: dict) -> None:
  """`prepared_languages` on each moment: the languages whose subtitles already exist for the
  moment's WHOLE default passage (no new work). A trimmed or extended passage is not covered."""
  found: dict = {}
  if view["moments"]:
    try:
      found = await video_extras.prepared_languages(view["source_id"], source.get("audio_language_used"))
    except Exception as e:  # noqa: BLE001 - the analysis is served whatever happens
      print(f"[clipper] sous-titres préparés illisibles source={view['source_id']} : {e}")
  for moment in view["moments"]:
    moment["prepared_languages"] = found.get(moment["id"], [])


async def source_view(
  source: dict, moments: list[dict], is_admin: bool = False, rejected_moments: list[dict] | None = None,
  step_history: list[dict] | None = None, task_status: dict | None = None, gemini_runs: list[dict] | None = None,
  signer: Optional[media_tokens.MediaSigner] = None,
) -> dict:
  start = source.get("requested_start_seconds")
  end = source.get("requested_end_seconds")
  rejected_moments = rejected_moments or []

  view = {
    "source_id":  str(source.get("source_id") or source.get("id")),
    "status":     source["status"],
    "title":      source.get("title"),
    "platform":   source.get("platform"),
    "message":    source.get("message"),
    "error":      source.get("error"),
    "error_code": source.get("error_code"),
    "created_at": source.get("created_at"),
    "updated_at": source.get("updated_at"),
    "audio_language_requested": source.get("audio_language_requested"),
    "audio_language_used":      source.get("audio_language_used"),
    "audio_language_fallback":  bool(source.get("audio_language_fallback")),
    # A boolean, never the path: the front can offer playback as soon as the proxy is ready, before the
    # analysis ends.
    "proxy_ready": bool(source.get("proxy_path")) and source.get("purged_at") is None,
    # Step progress and non blocking warnings, for users and admins: no costs, only progress.
    "transcribe": bool(source.get("transcribe", True)),
    "steps":      source.get("steps") or {},
    "warnings":   source.get("warnings") or [],
    # Source data and contents are never deleted. Only video files (720p proxy, audio) expire, 48 h
    # after the last access, and come back through POST /clipper/sources/{id}/prepare.
    # `files_state`: ready, expired or preparing. Thumbnails are still served.
    **_files_view(source),
    # Analysed duration is shown to everyone, unlike the tokens and costs below.
    "analyzed_start_seconds": float(start) if start is not None else None,
    "analyzed_end_seconds":   float(end) if end is not None else None,
    "analyzed_minutes":       round((float(end) - float(start)) / 60, 2) if start is not None and end is not None else None,
    "project_id": str(source["project_id"]) if source.get("project_id") else None,
    "moments": [moment_view(m, is_admin, signer) for m in moments],  # prepared_languages added below
    # Rejected by verify: never hidden, only listed apart. They can be selected like any content.
    "rejected_moments": [moment_view(m, is_admin, signer) for m in rejected_moments],
  }

  if is_admin:
    all_moments = moments + rejected_moments
    # Tokens, costs, models and prompt version are never exposed to non admin accounts.
    view.update({
      "prompt_version":       source.get("prompt_version"),
      "gemini_model":         source.get("gemini_model"),
      "gemini_tokens":        source.get("gemini_tokens"),
      "gemini_input_tokens":  source.get("gemini_input_tokens"),
      "gemini_output_tokens": source.get("gemini_output_tokens"),
      "gemini_thinking_tokens": source.get("gemini_thinking_tokens"),
      "transcribe_model":     source.get("transcribe_model"),
      "transcribe_minutes":   float(source["transcribe_minutes"]) if source.get("transcribe_minutes") is not None else None,
      "cost_estimate":        float(source["cost_estimate"]) if source.get("cost_estimate") is not None else None,
      # The verify cost is reported apart from cost_estimate, summed from ALL moments (a rejected one also
      # cost a call), since the verify model may differ between retries.
      "verify_input_tokens":    sum(m.get("verify_input_tokens") or 0 for m in all_moments),
      "verify_output_tokens":   sum(m.get("verify_output_tokens") or 0 for m in all_moments),
      "verify_thinking_tokens": sum(m.get("verify_thinking_tokens") or 0 for m in all_moments),
      "verify_cost_estimate":   await estimate_verify_cost(
        sum(m.get("verify_input_tokens") or 0 for m in all_moments),
        sum(m.get("verify_output_tokens") or 0 for m in all_moments),
        sum(m.get("verify_thinking_tokens") or 0 for m in all_moments),
      ),
      # History of every attempt of every step, admin only. Unlike `steps`, it is never overwritten.
      #
      # _json_safe_row is applied again here: the live stream uses a plain json.dumps, which cannot
      # serialise UUID or datetime values.
      "step_history": [clipper_store._json_safe_row(h) for h in (step_history or [])],
      # Actual scheduling state ("queued", "attempt 2/3"), which `steps` cannot tell. Admin only.
      "task_status": (
        {
          "status": task_status["status"], "attempt": task_status["attempt"],
          "max_attempts": task_status["max_attempts"], "locked_by": task_status.get("locked_by"),
          "error_kind": task_status.get("error_kind"),
        } if task_status else None
      ),
      # Gemini calls per slice, including 'started' ones never resolved. Admin only.
      "gemini_runs": [_gemini_run_view(clipper_store._json_safe_row(r)) for r in (gemini_runs or [])],
    })

  await _add_prepared_languages(view, source)
  return view


def moment_view(m: dict, is_admin: bool, signer: Optional[media_tokens.MediaSigner] = None) -> dict:
  # When verify corrected the text, ALL corrected texts are shown (display_* and publish_*).
  # Gemini's raw texts stay in the database.
  texts = effective_texts(m)
  display_title       = texts["display_title"]
  display_description = texts["display_description"]
  publish_title        = texts["publish_title"]
  publish_hook         = texts["publish_hook"]
  publish_description  = texts["publish_description"]
  publish_hashtags     = texts["publish_hashtags"]

  def _segment_view(s: dict) -> dict:
    seg = {"start": float(s["start"]), "end": float(s["end"])}
    if is_admin:
      # start_visual and end_visual are internal, like `reason`.
      seg["start_visual"] = s.get("start_visual")
      seg["end_visual"] = s.get("end_visual")
    return seg

  view = {
    "id":                   str(m["id"]),
    "format":               m["format"],
    "theme":                m.get("theme"),
    "segments":             [_segment_view(s) for s in (m.get("segments") or [])],
    "category":             m["category"],
    "display_title":        display_title,
    "display_description":  display_description,
    "publish_title":        publish_title,
    "publish_hook":         publish_hook,
    "publish_description":  publish_description,
    "publish_hashtags":     publish_hashtags or [],
    "score":                int(m["score"]) if m.get("score") is not None else None,
    "monetizable":          bool(m.get("monetizable")),
    "verify_status":        m.get("verify_status"),
    # May 404 if the files expired; the front relies on `files_available`.
    "thumbnail_url": _moment_thumbnail_url(str(m["id"]), signer) if m.get("thumbnail_path") else None,
  }
  if is_admin:
    # Free text from the verify model, admin only: its quality is not guaranteed. Users see
    # `display_description`.
    view["verify_what_happens"] = m.get("verify_what_happens")
    view["reason"] = m.get("reason")
    # Gemini's raw texts before any correction by verify (admin only).
    view["gemini_display_title"] = m.get("display_title")
    view["gemini_display_description"] = m.get("display_description")
    view["gemini_publish_title"] = m["publish_title"]
    view["gemini_publish_hook"] = m.get("publish_hook")
    view["gemini_publish_description"] = m.get("publish_description")
    view["gemini_publish_hashtags"] = m.get("publish_hashtags") or []
    view["verify_input_tokens"] = m.get("verify_input_tokens")
    view["verify_output_tokens"] = m.get("verify_output_tokens")
    view["verify_thinking_tokens"] = m.get("verify_thinking_tokens")
  return view


def _moment_thumbnail_url(moment_id: str, signer: Optional[media_tokens.MediaSigner]) -> str:
  """A signed URL (usable in `<img>`, valid until `media_expires_at`); without a signer, the bare path (JWT required)."""
  return signer.moment_thumbnail(moment_id) if signer else f"/clipper/moments/{moment_id}/thumbnail"


def _files_expire_at(row: dict, ttl_hours: Optional[float]) -> Optional[datetime]:
  """Earliest removal of the video files (same rule as the cleaner: last access + TTL)."""
  last = row.get("last_accessed_at") or row.get("updated_at")
  if not ttl_hours or last is None or row.get("purged_at") is not None:
    return None
  return last + timedelta(hours=ttl_hours)


def history_list_item_view(row: dict, is_admin: bool, signer: Optional[media_tokens.MediaSigner] = None,
                            files_ttl_hours: Optional[float] = None) -> dict:
  view = {
    "source_id":       str(row["id"]),
    "url":             row.get("url"),
    "title":           row.get("title"),
    "platform":        row.get("platform"),
    "status":          row.get("status"),
    "created_at":      row.get("created_at"),
    "transcribe":      bool(row.get("transcribe", True)),
    "warnings":        row.get("warnings") or [],
    "contents_count":  row.get("contents_count") or 0,
    "moments_count":   row.get("moments_count"),
    "clips_count":     row.get("clips_count"),
    "moment_scores":   [int(score) for score in (row.get("moment_scores") or [])],
    "channel_name":    row.get("channel_name"),
    "duration_seconds": row.get("duration_seconds"),
    # The analysis itself is never deleted by this server: there is no end date to give.
    "retention_ends_at": None,
    # When its video files can be removed (they are rebuilt on demand); null once already removed.
    "files_expire_at": _files_expire_at(row, files_ttl_hours),
    **_files_view(row),
    "project_id": str(row["project_id"]) if row.get("project_id") else None,
    "thumbnail_url": (
      _moment_thumbnail_url(str(row["top_moment_id"]), signer)
      if row.get("top_moment_id") and row.get("top_thumbnail_path") else None
    ),
  }
  if is_admin:
    view.update({
      "prompt_version": row.get("prompt_version"),
      "gemini_model":   row.get("gemini_model"),
      "gemini_tokens": (
        (row.get("gemini_input_tokens") or 0) + (row.get("gemini_output_tokens") or 0) + (row.get("gemini_thinking_tokens") or 0)
      ),
      "cost_estimate": float(row["cost_estimate"]) if row.get("cost_estimate") is not None else None,
      "error_code":    row.get("error_code"),
    })
  return view


async def history_detail_view(
  source: dict, moments: list[dict], is_admin: bool, rejected_moments: list[dict] | None = None,
  step_history: list[dict] | None = None, task_status: dict | None = None, gemini_runs: list[dict] | None = None,
  signer: Optional[media_tokens.MediaSigner] = None,
) -> dict:
  view = await source_view(
    source, moments, is_admin, rejected_moments,
    step_history=step_history, task_status=task_status, gemini_runs=gemini_runs, signer=signer,
  )
  url = source.get("url")
  platform = source.get("platform")
  words = source.get("transcript_words") or []
  transcribe_enabled = bool(source.get("transcribe", True))

  for entry in view["moments"] + view["rejected_moments"]:
    segments = entry["segments"]
    first_start = segments[0]["start"] if segments else None
    entry["source_link"] = (
      timestamped_link(url, platform, first_start) if url and first_start is not None else None
    )
    entry["transcript"] = _slice_transcript(words, segments) if transcribe_enabled else None

  view["url"] = url
  return view


def _slice_transcript(words: list[dict], segments: list[dict]) -> list[dict]:
  """Transcript of one extract: `transcript_words` (the whole analysed range) filtered on its bounds."""
  if not words or not segments:
    return []
  return [w for w in words if any(seg["start"] <= w["start"] < seg["end"] for seg in segments)]


async def current_source_view(source_id: str, is_admin: bool,
                              signer: Optional[media_tokens.MediaSigner] = None) -> Optional[tuple[dict, dict]]:
  """(raw source, view filtered by is_admin), read from the database because the analysis runs in the
  worker. Used by the unified tracking."""
  source = await clipper_store.db_get_source_json_safe(source_id)
  if not source:
    return None
  moments, rejected_moments = [], []
  if source["status"] == clipper_store.ANALYZED:
    moments = await clipper_store.db_get_moments(source_id)
    rejected_moments = await clipper_store.db_get_rejected_moments(source_id)
  step_history = await clipper_store.db_get_step_history(source_id) if is_admin else None
  task_status = await task_queue.get_latest_task_for_entity("clipper_source", source_id) if is_admin else None
  gemini_runs = await clipper_store.db_get_gemini_runs(source_id) if is_admin else None
  view = await source_view(
    source, moments, is_admin, rejected_moments,
    step_history=step_history, task_status=task_status, gemini_runs=gemini_runs, signer=signer,
  )
  return source, view
