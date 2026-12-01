"""Orchestration of one analysis, and preparation of a retry."""
import asyncio
import os
import shutil
from ... import clipper_store, task_queue
from ...storage import fsops, paths
from ...config import (
  PI_CIRCUIT_BREAKER_OPEN_SECONDS, SILENCE_MIN_DURATION_SECONDS, SILENCE_NOISE_DB,
  SILENCE_SEARCH_WINDOW_SECONDS, YTDLP_PROXY_PLATFORMS,
)
from .. import budget, ffmpeg
from ..clipper_errors import ClipperError, map_download_error
from ..clipper_timeline import offset_contents, offset_words
from ..email import send_clipper_moments_ready
from ..pricing import estimate_analysis_cost, estimate_verify_cost
from ..recalibrate import recalibrate_moments, recalibrate_moments_by_silence
from psycopg.types.json import Jsonb
from .common import _now_iso, _project_id_of, _run_to_completion, _tracked_critical_step
from .detection import _detect_and_transcribe
from .downloads import _download_range, _settle_source_download, _start_youtube_variant_downloads
from .failures import _handle_failure
from .media import _make_lowres_and_audio, _run_proxy_step, _run_thumbnails_step
from .verification import _run_verify_step


def _steps_to_run(resume: dict | None, only_steps: set[str] | None) -> list[str]:
  """Steps to run. `only_steps` wins (targeted retry); otherwise every step that is not done or skipped
  in `resume`, or all of them for a new analysis (resume=None).

  Each unfinished step is selected on its own, never "the first one and all that follow": `download`
  runs in the background and can fail after later steps succeeded, and restarting from it would call
  Gemini again, and bill it, on a plain retry."""
  if only_steps:
    return [s for s in clipper_store.ALL_STEPS if s in only_steps]
  if not resume:
    return list(clipper_store.ALL_STEPS)
  steps_state = resume.get("steps") or {}
  done_or_skipped = {
    s for s in clipper_store.ALL_STEPS if (steps_state.get(s) or {}).get("status") in ("done", "skipped")
  }
  return [s for s in clipper_store.ALL_STEPS if s not in done_or_skipped]


async def prepare_retry(
  source_id: str, user_id: str, requested_steps: list[str] | None, force: bool,
  thinking_level: str | None = None,
) -> dict:
  """Validates and prepares a retry (POST /clipper/sources/{id}/retry). Starts nothing: returns the
  arguments of `run_analysis` and a summary for the response.

  thinking_level overrides GEMINI_THINKING_LEVEL for this retry; unused if Gemini is not replayed."""
  source = await clipper_store.ensure_source_in_memory(source_id)
  if source is None:
    raise ClipperError("INTERNAL", "Source introuvable.")
  if str(source.get("user_id")) != str(user_id):
    raise ClipperError("INTERNAL", "Accès refusé.")
  if source.get("status") in clipper_store.ACTIVE_STATUSES:
    raise ClipperError("INTERNAL", "Cette source est déjà en cours d'analyse.")

  only_steps = set(requested_steps) if requested_steps else None
  unknown = (only_steps or set()) - set(clipper_store.ALL_STEPS)
  if unknown:
    raise ClipperError("INTERNAL", f"Étape(s) inconnue(s) : {', '.join(sorted(unknown))}")

  steps_state = source.get("steps") or {}
  already_billed = {
    s for s in ("gemini", "whisper", "verify")
    if (steps_state.get(s) or {}).get("status") == "done"
  }
  if only_steps and not force and (only_steps & already_billed):
    raise ClipperError(
      "INTERNAL",
      "Ces étapes ont déjà un résultat en base (" + ", ".join(sorted(only_steps & already_billed)) + ") — "
      "passe force=true pour les relancer (nouveau coût Gemini/Whisper).",
    )

  steps_to_run = _steps_to_run(source, only_steps)
  new_cost_may_be_incurred = bool({"gemini", "whisper"} & set(steps_to_run))

  # The budget guard applies only if this retry can cost money (retrying thumbnails or verify alone is
  # never blocked). Checked BEFORE the status change, so a refused retry never leaves the source
  # "analyzing" with no task behind it.
  if new_cost_may_be_incurred:
    await budget.assert_launch_allowed()

  # Copy before any write: `source` is the very dict held in memory. Without a snapshot, the updates
  # below would change `resume` while run_analysis reads it (new tokens would be counted twice).
  resume_snapshot = dict(source)

  await clipper_store.update_source(
    source_id, status=clipper_store.ANALYZING, error=None, error_code=None,
    message="Reprise de l'analyse...",
  )

  run_kwargs = dict(
    source_id=source_id, user_id=str(source["user_id"]), url=source["url"], platform=source["platform"],
    requested_start=float(source["requested_start_seconds"]), requested_end=float(source["requested_end_seconds"]),
    channel_name=source.get("channel_name"), video_title=source.get("title"),
    audio_language=source.get("audio_language_used"), transcribe=bool(source.get("transcribe", True)),
    resume=resume_snapshot, only_steps=only_steps, thinking_level=thinking_level,
  )
  return {
    "steps_to_run": steps_to_run,
    "new_cost_may_be_incurred": new_cost_may_be_incurred,
    "run_kwargs": run_kwargs,
  }


def _analysis_price(source_id: str) -> int:
  """The price fixed when the analysis was launched (stored on the source, in memory as in the database),
  never recomputed. A source without one (before migration 96) was debited 1 credit."""
  return (clipper_store.get_source(source_id) or {}).get("analysis_credits") or 1


async def run_analysis(
  source_id: str, user_id: str, url: str, platform: str,
  requested_start: float, requested_end: float,
  channel_name: str | None, video_title: str | None,
  audio_language: str | None = None, transcribe: bool = True,
  resume: dict | None = None, only_steps: set[str] | None = None,
  thinking_level: str | None = None, lease: "task_queue.TaskLease | None" = None,
  attempt: int = 1, max_attempts: int = 1,
) -> None:
  """The whole analysis of a source: download, proxy, 360p and audio, then Gemini and transcription in
  parallel, recalibration and thumbnails.

  Stops at `analyzed` (moments saved, possibly none); selection and rendering are not done here.

  `resume` / `only_steps`: retry. A step already done in `resume` is reused without being replayed,
  so without calling Gemini or Whisper, unless listed in `only_steps`.

  `lease`: the queue task behind this run. Its id records that a forced step ran
  (task_queue.mark_forced_step_done), so a later resume of the same task does not force it again; its
  three fields also fence the per-slice persistence against a late write from a former owner.
  None outside the queue.

  `attempt` / `max_attempts`: decide whether a business failure is final (last attempt or permanent
  error) or will be retried; only a final one sends the e-mail and counts (_handle_failure). The
  default 1/1 is always final."""
  # Set BEFORE any step update: clipper_store._update_step reads it to tag the step history.
  await clipper_store.update_source(source_id, current_attempt=attempt)

  # No 1080p file is kept: `source_video` is temporary, downloaded only when a native 360p or 720p
  # variant is unavailable, and deleted with the run's folder.
  work_dir = paths.tmp_dir(lease.task_id if lease is not None else source_id)
  source_video = os.path.join(work_dir, "source.mp4")
  fsops.ensure_dir(paths.source_dir(source_id))
  proxy = paths.proxy_path(source_id)
  lowres = resume.get("lowres_path") if resume else None
  lowres = lowres or paths.lowres_path(source_id)
  audio = resume.get("audio_path") if resume else None
  audio = audio or paths.audio_path(source_id)
  range_duration = requested_end - requested_start
  video_minutes = range_duration / 60

  steps_to_run = set(_steps_to_run(resume, only_steps))
  resume_steps_state = (resume or {}).get("steps") or {}
  already_analyzed = bool(resume) and resume.get("status") == clipper_store.ANALYZED

  def _already_done(step: str) -> bool:
    return resume is not None and step not in steps_to_run and (resume_steps_state.get(step) or {}).get("status") == "done"

  async def _done_and_valid(step: str, *paths: str | None) -> bool:
    """Like _already_done, but also checks the persisted files with ffprobe: a missing or corrupt file is
    never reused. Only download, lowres_audio and proxy_720p produce files, so this can never trigger
    another paid call."""
    if not _already_done(step):
      return False
    for path in paths:
      if not path:
        return False
      try:
        await ffmpeg.ensure_valid_media(path)
      except ClipperError as e:
        print(f"[clipper] source={source_id} étape '{step}' marquée done mais fichier invalide ({path}) : "
              f"{e.message} — régénération automatique.")
        await clipper_store.add_warning(
          source_id, f"Un fichier de l'étape « {step} » était corrompu ou manquant : régénéré automatiquement.",
        )
        return False
    return True

  # Temporary fallback download in the background (YouTube, when a native variant is missing), else None.
  # Also used to cancel it if the analysis fails or is cancelled.
  source_task: asyncio.Task | None = None
  proxy_task: asyncio.Task | None = None
  lowres_native: str | None = None
  proxy_native: str | None = None
  # Same cancellation guard as source_task: started before the thumbnails and awaited right after.
  verify_task: asyncio.Task | None = None

  # Proxy circuit breaker, checked BEFORE the try block: a task that cannot use the residential proxy
  # now goes back to the queue without consuming an attempt or touching the source, instead of failing.
  # Irrelevant when nothing needs downloading or the platform does not use the proxy.
  # `download` owns no file: it is done when its derivatives (360p, audio, 720p proxy) are all valid.
  lowres_audio_already_valid = await _done_and_valid(
    "lowres_audio",
    resume.get("lowres_path") if resume else None,
    resume.get("audio_path") if resume else None,
  )
  proxy_already_valid = await _done_and_valid("proxy_720p", resume.get("proxy_path") if resume else None)
  download_already_valid = _already_done("download") and lowres_audio_already_valid and proxy_already_valid
  if not download_already_valid and platform in YTDLP_PROXY_PLATFORMS and lease is not None:
    if not await task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease):
      raise task_queue.TaskRequeueWithoutAttempt(
        "Téléchargement via le proxy résidentiel temporairement indisponible (disjoncteur ouvert).",
        retry_delay_seconds=PI_CIRCUIT_BREAKER_OPEN_SECONDS,
      )

  try:
    # ── download ──────────────────────────────────────────────────────────
    if download_already_valid:
      pass
    elif platform == "youtube":
      # Native 360p and 720p variants in parallel, no 1080p. If one is not offered, a temporary fallback
      # download (`source_task`) provides it. A variant that is already valid is not downloaded again.
      source_task, lowres_native, proxy_native = await _start_youtube_variant_downloads(
        source_id, work_dir, url, requested_start, requested_end, source_video, audio_language,
        need_lowres_native=not lowres_audio_already_valid, need_proxy_native=not proxy_already_valid,
      )
    else:
      await _tracked_critical_step(source_id, "download", _download_range(
        source_id, url, platform, requested_start, requested_end, source_video, audio_language, work_dir,
      ))

    await clipper_store.update_source(source_id, status=clipper_store.ANALYZING)

    # ── lowres_audio ──────────────────────────────────────────────────────
    # The 360p copy and the audio run first and alone, with every core; the 720p proxy starts only once
    # they are ready, so it never competes with them on the critical path.
    if lowres_audio_already_valid:
      lowres, audio = resume["lowres_path"], resume["audio_path"]
      for native in (lowres_native,):
        if native and os.path.exists(native):
          shutil.rmtree(os.path.dirname(native), ignore_errors=True)
    else:
      # Only announced if the step really runs, so a targeted retry never shows work already done.
      await clipper_store.update_source(source_id, message="Génération de la version basse résolution (360p) et extraction audio...")
      await _tracked_critical_step(source_id, "lowres_audio", _make_lowres_and_audio(
        source_id, source_task, source_video, lowres, audio, lowres_native,
      ))
      await clipper_store.update_source(source_id, lowres_path=lowres, audio_path=audio)

    # The 720p proxy only serves the front's player. It starts once 360p and audio are ready, runs next
    # to Gemini and Whisper, is never awaited before `analyzed` and never fails the analysis. Its ffmpeg
    # threads are limited (CLIPPER_PROXY_FFMPEG_THREADS).
    if not proxy_already_valid:
      proxy_task = asyncio.create_task(_run_proxy_step(source_id, source_task, source_video, proxy, proxy_native))
    elif proxy_native and os.path.exists(proxy_native):
      shutil.rmtree(os.path.dirname(proxy_native), ignore_errors=True)

    # ── gemini + whisper (parallel, each persisted as soon as it answers) ──
    gemini_already_done = _already_done("gemini") and resume.get("gemini_contents_raw") is not None
    gemini_resume = (
      (resume["gemini_contents_raw"], resume.get("gemini_input_tokens") or 0,
       resume.get("gemini_output_tokens") or 0, resume.get("gemini_thinking_tokens") or 0,
       resume.get("gemini_run_id"))
      if gemini_already_done else None
    )
    whisper_already_done = _already_done("whisper") and resume.get("transcript_words_raw") is not None
    whisper_resume = resume["transcript_words_raw"] if whisper_already_done else None

    forced_gemini_rerun = bool(only_steps and "gemini" in only_steps
                                and (resume_steps_state.get("gemini") or {}).get("status") == "done")
    forced_whisper_rerun = bool(only_steps and "whisper" in only_steps and transcribe
                                 and (resume_steps_state.get("whisper") or {}).get("status") == "done")

    gemini_will_run = gemini_resume is None
    whisper_will_run = transcribe and whisper_resume is None
    # If either one really runs, `contents` and `words` are NEW: the moments already saved must be
    # replaced, not patched.
    contents_regenerated = gemini_will_run or whisper_will_run
    # verify is independent: retrying "verify" alone must not call Gemini, and retrying Gemini does not
    # rerun it by itself.
    verify_will_run = not _already_done("verify")
    if gemini_will_run or whisper_will_run:
      if gemini_will_run and whisper_will_run:
        detect_message = "Détection des contenus (Gemini) et transcription (Whisper) en cours..."
      elif gemini_will_run:
        detect_message = "Détection des contenus (Gemini) en cours..."
      else:
        detect_message = "Transcription (Whisper) en cours..."
      await clipper_store.update_source(source_id, message=detect_message)

    contents_raw, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, words, gemini_run_id = await _detect_and_transcribe(
      source_id, lowres, audio, platform, channel_name, video_title, range_duration, audio_language,
      transcribe=transcribe, gemini_resume=gemini_resume, whisper_resume=whisper_resume,
      thinking_level=thinking_level, attempt=attempt, lease=lease,
    )

    if forced_gemini_rerun:
      gemini_input_tokens += resume.get("gemini_input_tokens") or 0
      gemini_output_tokens += resume.get("gemini_output_tokens") or 0
      gemini_thinking_tokens += resume.get("gemini_thinking_tokens") or 0
      await clipper_store.update_source(
        source_id, gemini_input_tokens=gemini_input_tokens, gemini_output_tokens=gemini_output_tokens,
        gemini_thinking_tokens=gemini_thinking_tokens,
        gemini_tokens=gemini_input_tokens + gemini_output_tokens + gemini_thinking_tokens,
      )
      await clipper_store.add_warning(
        source_id, "Gemini relancé manuellement (force=true) : coût supplémentaire engagé en plus de l'appel précédent.",
      )
      if lease:
        await task_queue.mark_forced_step_done(lease.task_id, "gemini")

    whisper_minutes_for_cost = 0.0
    if transcribe:
      whisper_minutes_for_cost = video_minutes
      if forced_whisper_rerun:
        prior_minutes = float(resume.get("transcribe_minutes") or 0)
        whisper_minutes_for_cost += prior_minutes
        await clipper_store.update_source(source_id, transcribe_minutes=whisper_minutes_for_cost)
        await clipper_store.add_warning(
          source_id, "Whisper relancé manuellement (force=true) : coût supplémentaire engagé en plus de l'appel précédent.",
        )
        if lease:
          await task_queue.mark_forced_step_done(lease.task_id, "whisper")

    # ── recalibration (always recomputed from contents_raw and words: fast, deterministic and
    # consistent even on a partial resume) ──────
    await clipper_store.update_source(
      source_id, message="Recalage des bornes sur les mots..." if words else "Recalage des bornes...",
    )
    await clipper_store.step_start(source_id, "recalibrate")
    try:
      if words:
        contents = recalibrate_moments(contents_raw, words)
      elif not transcribe:
        silences = await ffmpeg.detect_silences(source_id, audio, SILENCE_NOISE_DB, SILENCE_MIN_DURATION_SECONDS)
        contents = recalibrate_moments_by_silence(contents_raw, silences, SILENCE_SEARCH_WINDOW_SECONDS)
      else:
        contents = contents_raw
      await clipper_store.step_done(source_id, "recalibrate")
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = (
        e if isinstance(e, ClipperError) else
        map_download_error(str(e)) if isinstance(e, RuntimeError) else
        ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      )
      await clipper_store.step_failed(source_id, "recalibrate", err.code, err.message)
      raise err

    # verify (non critical) starts BEFORE the offset, to read segments in file seconds like the
    # thumbnails and cut the right clips from `lowres`. It runs next to the thumbnails.
    verify_task = (
      asyncio.create_task(_run_verify_step(source_id, lowres, contents, audio_language)) if verify_will_run else None
    )

    # Wait for the fallback download and the proxy: thumbnails read the proxy, or else that file.
    # A failed download is already recorded by _start_youtube_variant_downloads.
    await _settle_source_download(source_id, source_task)
    if proxy_task is not None:
      await proxy_task  # never raises (non critical step): thumbnails read the proxy

    # ── thumbnails (non critical) ─────────────────────────────────────────────
    await clipper_store.update_source(source_id, message="Génération des miniatures...")
    thumb_dir = paths.thumbnails_dir(source_id)
    thumb_source = next((p for p in (proxy, source_video) if os.path.isfile(p)), proxy)
    contents = await _run_thumbnails_step(source_id, thumb_source, thumb_dir, contents)

    if verify_task is not None:
      contents, verify_in_tok, verify_out_tok, verify_think_tok = await verify_task
      # The verify cost is reported apart from cost_estimate but goes into the same global log, because the
      # budget caps cover Gemini, verify and Whisper together.
      await budget.record_cost(
        "verify", await estimate_verify_cost(verify_in_tok, verify_out_tok, verify_think_tok),
      )

    # The offset is applied AFTER recalibration and thumbnails, which work in file seconds: storage uses
    # seconds of the source video, like the saved words.
    contents = offset_contents(contents, requested_start)
    words_stored = offset_words(words, requested_start) if words else words

    cost_estimate = await estimate_analysis_cost(
      gemini_input_tokens, gemini_output_tokens, whisper_minutes_for_cost, gemini_thinking_tokens,
    )
    await clipper_store.update_source(source_id, cost_estimate=cost_estimate)
    # Logged whenever a call was made, even with no content: budget caps are about real spending.
    await budget.record_cost("gemini_whisper", cost_estimate)

    if not contents:
      if not already_analyzed:
        # A valid result, not a failure: the cost is logged but no credit is debited.
        await clipper_store.db_record_empty(
          user_id, video_minutes, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, cost_estimate,
        )
      if contents_regenerated:
        # This run called the AI again and kept nothing: the former moments are no longer active, but they
        # are never deleted (clip settings and renders stay attached to them).
        await clipper_store.db_supersede_moments(source_id)
      await clipper_store.update_source(
        source_id, status=clipper_store.ANALYZED,
        message="Aucun moment assez fort trouvé dans cette vidéo.",
      )
      try:
        fsops.delete_path(paths.source_dir(source_id), "analyse sans moment : rien à conserver")
        await clipper_store.update_source(source_id, purged_at=_now_iso(), purged_reason="no_moments")
      except OSError as e:
        print(f"[clipper] source={source_id} nettoyage incomplet, purged_at non posé : {e}")
      return

    async def _debit_and_deliver() -> None:
      if not already_analyzed:
        await clipper_store.db_record_success(
          user_id, source_id, video_minutes, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens,
          cost_estimate, len(contents), credits=_analysis_price(source_id),
        )

      # include_all with a local filter: retrying verify alone must also recheck moments rejected before.
      existing_moments = [
        m for m in await clipper_store.db_get_moments(source_id, include_all=True) if not m.get("superseded_at")
      ]
      if existing_moments and not contents_regenerated:
        # Resuming an `analyzed` source without replaying the AI (thumbnails or verify only): contents did
        # not change, so only the thumbnail or verification status is patched.
        for moment, content in zip(existing_moments, contents):
          new_thumb = content.get("thumbnail_path")
          if new_thumb and moment.get("thumbnail_path") != new_thumb:
            await clipper_store.db_set_moment_thumbnail(str(moment["id"]), new_thumb)
          if verify_will_run:
            await clipper_store.db_update_moment_verify(
              str(moment["id"]), content.get("verify_status", "unverified"), content.get("verify_what_happens"),
              content.get("verify_corrected_display_title"), content.get("verify_corrected_display_description"),
              content.get("verify_corrected_publish_title"), content.get("verify_corrected_publish_hook"),
              content.get("verify_corrected_publish_description"), content.get("verify_corrected_publish_hashtags"),
              content.get("verify_input_tokens") or 0, content.get("verify_output_tokens") or 0,
              content.get("verify_thinking_tokens") or 0, content.get("verify_model"),
            )
      else:
        # The AI returned a new result (forced retry): the former moments are superseded, never deleted.
        if existing_moments:
          await clipper_store.db_supersede_moments(source_id)
        await clipper_store.db_insert_moments(source_id, contents, gemini_run_id=gemini_run_id)

      source_row = clipper_store.get_source(source_id) or {}
      await clipper_store.update_source(
        source_id, status=clipper_store.ANALYZED, message="Moments prêts.",
        transcript_words=Jsonb(words_stored) if words_stored else None,
        last_accessed_at=_now_iso(),  # starts the retention clock of the proxy and audio
      )
      # The 360p copy only served Gemini and verify. A retry that needs it rebuilds it.
      fsops.delete_quietly(lowres, "analyse terminée : 360p Gemini inutile")
      await clipper_store.update_source(source_id, lowres_path=None)
      if not already_analyzed:
        await send_clipper_moments_ready(user_id, source_id, source_row.get("title"), contents, await _project_id_of(source_id))

    # From the debit on, nothing is left half done: a cancellation arriving now waits until the
    # moments are saved and the analysis is marked analyzed (its credit was used for them).
    await _run_to_completion(_debit_and_deliver())

  except asyncio.CancelledError:
    # Otherwise the fallback download, the proxy and verify would keep running after the cancellation.
    for background in (source_task, proxy_task, verify_task):
      if background is not None and not background.done():
        background.cancel()
    raise
  except Exception as e:
    for background in (source_task, proxy_task, verify_task):
      if background is not None and not background.done():
        background.cancel()
    err = (
      e if isinstance(e, ClipperError) else
      map_download_error(str(e)) if isinstance(e, RuntimeError) else
      ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
    )
    await _handle_failure(source_id, user_id, err, attempt, max_attempts)
  finally:
    # The temporary source and partial fragments never outlive the run.
    fsops.delete_quietly(work_dir, "analyse terminée : dossier temporaire")
