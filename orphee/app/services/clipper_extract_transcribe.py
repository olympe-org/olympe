"""Whisper transcription of ONE selected extract (a moment), unlike the full transcription made during
the analysis to recalibrate boundaries.

The audio comes from, in order: the local audio, the local proxy, or, when files expired, a
download of the needed audio segment only. Timestamps are moved to the SOURCE timeline, saved at
once and never recomputed for the same configuration. All calls go through services/transcribe.py."""
import os
import shutil
import tempfile

from .. import clipper_store, llm_mode, task_queue
from ..config import RESOURCE_CONTENTION_RETRY_SECONDS, TRANSCRIBE_MODEL, WHISPER_PRICE_PER_MINUTE
from ..storage import fsops, paths, retention
from . import budget, ffmpeg, source_audio
from . import transcribe as transcribe_service
from .clipper_errors import ClipperError
from .clipper_timeline import offset_words
from .languages import to_whisper_language


# The subtitle_language column of the cache key is always NULL (original language); translation is a
# separate service.
_ORIGINAL_LANGUAGE = None


def _pick_local_source_file(moment: dict) -> str | None:
  """Lightest valid local file first: audio.mp3, then the 720p proxy. Without one, the caller downloads
  only the needed audio segment. Only existence is checked here; the caller validates the content
  when extracting."""
  for path in (moment.get("audio_path"), moment.get("proxy_path")):
    if path and os.path.exists(path):
      return path
  return None


async def transcribe_extract(
  moment_id: str, start: float | None = None, end: float | None = None,
  lease: "task_queue.TaskLease | None" = None,
) -> dict:
  """Transcribes an extract of a moment, or reads it from the cache, ALWAYS in the original audio
  language; other subtitle languages come from translation (montage/translations.py).
  [start, end] (source timeline) are the bounds of the edited clip, by default the moment's.
  Returns the orphee_clipper_extract_transcripts row (status 'done')."""
  moment = await clipper_store.db_get_moment_for_transcription(moment_id)
  if moment is None:
    raise ClipperError("INTERNAL", "Moment introuvable.")
  await retention.touch_source(str(moment["source_id"]))  # last access: keeps the proxy and audio 48 h longer

  original_language = moment.get("audio_language_used")
  start_abs = float(start if start is not None else moment["start_seconds"])
  end_abs = float(end if end is not None else moment["end_seconds"])
  # Cache key: start_seconds and end_seconds are NUMERIC(.., 3), so the key is the millisecond. A more
  # precise bound would never match, paying Whisper at every attempt. Audio and word offsets keep the
  # EXACT bounds, or the first word would fall before the clip and be dropped.
  key_start, key_end = round(start_abs, 3), round(end_abs, 3)
  transcribe_model = llm_mode.model_name(TRANSCRIBE_MODEL)
  requested_start = float(moment["requested_start_seconds"] or 0.0)
  file_start = start_abs - requested_start
  file_end = end_abs - requested_start

  existing = await clipper_store.db_get_extract_transcript(moment_id, key_start, key_end, _ORIGINAL_LANGUAGE, transcribe_model)
  if existing is not None and existing["status"] == "done":
    return existing  # never transcribed twice with the same configuration

  record_id = existing["id"] if existing is not None else await clipper_store.db_create_extract_transcript_pending(
    moment_id, key_start, key_end, _ORIGINAL_LANGUAGE, transcribe_model,
  )

  source_file = _pick_local_source_file(moment)
  work_dir = tempfile.mkdtemp(prefix="clipper_extract_audio_")
  try:
    audio_segment = os.path.join(work_dir, "segment.mp3")
    if source_file is not None:
      try:
        await ffmpeg.ensure_valid_media(source_file)
      except ClipperError as e:
        await clipper_store.db_fail_extract_transcript(record_id, e.message, e.code)
        raise
    try:
      if source_file is not None:
        await ffmpeg.extract_audio_segment_mono(moment_id, source_file, file_start, file_end, audio_segment)
      else:
        # Expired or never produced files: only the needed audio segment is downloaded, without waiting for
        # a restore.
        audio_segment = await source_audio.download_audio_segment(
          moment_id, moment.get("source_webpage_url") or moment["url"], moment.get("platform") or "",
          start_abs, end_abs, paths.tmp_dir(lease.task_id if lease is not None else f"extract-{moment_id}"),
          audio_language=original_language, lease=lease,
        )
      # Waits for a server-wide transcription slot. Not applied outside the queue (lease=None).
      if lease is not None:
        async with task_queue.resource_slot(task_queue.RESOURCE_TRANSCRIPTION, lease, RESOURCE_CONTENTION_RETRY_SECONDS):
          words_relative = await transcribe_service.transcribe_words(
            audio_segment, language=to_whisper_language(original_language),
          )
      else:
        words_relative = await transcribe_service.transcribe_words(
          audio_segment, language=to_whisper_language(original_language),
        )
    except task_queue.TaskRequeueWithoutAttempt:
      raise  # temporary contention is neither a failure nor a failed transcription
    except Exception as e:
      err = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      await clipper_store.db_fail_extract_transcript(record_id, err.message, err.code)
      if isinstance(err, ClipperError) and err.is_payment_exhausted:
        await budget.handle_billing_exhausted(err)
      raise err
  finally:
    shutil.rmtree(work_dir, ignore_errors=True)
    if source_file is None:
      fsops.delete_quietly(paths.tmp_dir(lease.task_id if lease is not None else f"extract-{moment_id}"),
                           "transcription d'extrait terminée : segment audio temporaire")

  words_absolute = offset_words(words_relative, start_abs)
  minutes_transcribed = (end_abs - start_abs) / 60
  cost_estimate = 0.0 if llm_mode.is_fake() else minutes_transcribed * WHISPER_PRICE_PER_MINUTE

  await clipper_store.db_finish_extract_transcript(record_id, words_absolute, minutes_transcribed, cost_estimate)
  # This spending counts towards the budget caps like detection and verify.
  await budget.record_cost("whisper_extract", cost_estimate)

  record = await clipper_store.db_get_extract_transcript(moment_id, key_start, key_end, _ORIGINAL_LANGUAGE, transcribe_model)
  if record is not None:
    return record
  # An empty read back should not happen; the transcript was just paid for, so it is returned from
  # memory rather than lost.
  return {
    "id": record_id, "moment_id": moment_id, "start_seconds": key_start, "end_seconds": key_end, "status": "done",
    "words": words_absolute, "minutes_transcribed": minutes_transcribed, "cost_estimate": cost_estimate,
  }
