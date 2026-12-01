"""Moment detection (Gemini) and transcription (Whisper), persisted as soon as each call returns."""
import asyncio
import shutil
import tempfile
from ... import admin_settings, clipper_store, llm_mode, task_queue
from ...config import (
  CLIPPER_ANALYSIS_MODE, CLIPPER_CHUNK_CONCURRENCY, CLIPPER_CHUNK_OVERLAP_SECONDS, CLIPPER_CHUNK_SECONDS,
  GEMINI_MODEL, GEMINI_THINKING_LEVEL, TRANSCRIBE_MODEL,
)
from .. import budget, clipper_chunking, gemini_clipper
from .. import transcribe as transcribe_service
from ..clipper_errors import ClipperError
from ..languages import to_whisper_language
from ..prompts.clipper_moments import PROMPT_VERSION
from psycopg.types.json import Jsonb


async def _detect_and_transcribe(
  source_id: str, lowres: str, audio: str, platform: str,
  channel_name: str | None, video_title: str | None, range_duration: float,
  audio_language: str | None = None, transcribe: bool = True,
  gemini_resume: tuple[list[dict], int, int, int, str | None] | None = None,
  whisper_resume: list[dict] | None = None,
  thinking_level: str | None = None, attempt: int = 1,
  lease: "task_queue.TaskLease | None" = None,
) -> tuple[list[dict], int, int, int, list[dict], str | None]:
  async def _gemini_and_reset():
    if gemini_resume is not None:
      return gemini_resume

    await clipper_store.step_start(source_id, "gemini")
    chunk_results: list[dict] | None = None
    # Model settings are resolved ONCE here, for both modes. Resolving them again further down could give
    # a different value, and the cache of finished chunks compares these exact values.
    effective_thinking_level = thinking_level or await admin_settings.get_effective(
      "clipper_thinking_level", GEMINI_THINKING_LEVEL,
    )
    effective_model = llm_mode.model_name(await admin_settings.get_effective("gemini_model", GEMINI_MODEL))
    try:
      if CLIPPER_ANALYSIS_MODE == "chunked":
        # One Gemini call per slice (clipper_chunking.py), so there is no single raw_text: each run has its
        # own. Each slice is persisted as soon as it ends: a 'done' slice with the same configuration is not
        # replayed, and one interrupted mid-call stays visible to admins as possibly billed.
        effective_chunk_seconds = await admin_settings.get_effective("clipper_chunk_seconds", CLIPPER_CHUNK_SECONDS)
        effective_chunk_overlap = await admin_settings.get_effective(
          "clipper_chunk_overlap_seconds", CLIPPER_CHUNK_OVERLAP_SECONDS,
        )
        effective_concurrency = await admin_settings.get_effective(
          "clipper_chunk_concurrency", CLIPPER_CHUNK_CONCURRENCY,
        )
        already_done_chunks = await clipper_store.db_get_done_gemini_chunks(source_id)

        async def _on_chunk_start(chunk_index: int, chunk_start: float, chunk_end: float) -> str:
          return await clipper_store.db_start_gemini_chunk_run(
            source_id, chunk_index, attempt, chunk_start, chunk_end,
            effective_model, PROMPT_VERSION, effective_thinking_level, audio_language,
          )

        async def _on_chunk_done(run_id, raw_text, contents, in_tok, out_tok, think_tok) -> None:
          # Fenced on the lease: if the task changed hands (a thread outliving its worker can finish its call
          # late), this write is ignored instead of overwriting the new owner's result. Without a lease, no fencing.
          ok = await clipper_store.db_finish_gemini_chunk_run(
            run_id, raw_text, contents, in_tok, out_tok, think_tok,
            task_id=lease.task_id if lease else None,
            worker_id=lease.worker_id if lease else None,
            lease_token=lease.lease_token if lease else None,
          )
          if lease and not ok:
            print(f"[clipper] source={source_id} run={run_id} : écriture tardive ignorée (bail déjà repris par un autre worker).")

        async def _on_chunk_failed(run_id, error) -> None:
          await clipper_store.db_fail_gemini_chunk_run(
            run_id, error,
            task_id=lease.task_id if lease else None,
            worker_id=lease.worker_id if lease else None,
            lease_token=lease.lease_token if lease else None,
          )

        work_dir = tempfile.mkdtemp(prefix="clipper_chunks_")
        try:
          contents, input_tokens, output_tokens, thinking_tokens, chunk_results = (
            await clipper_chunking.detect_contents_chunked(
              source_id, lowres, work_dir, platform, channel_name, video_title, range_duration,
              # The RESOLVED thinking level, never the raw one: a finished slice is reused only when it matches the
              # value stored by _on_chunk_start.
              audio_language=audio_language, thinking_level=effective_thinking_level,
              chunk_seconds=effective_chunk_seconds, overlap_seconds=effective_chunk_overlap,
              concurrency=effective_concurrency,
              gemini_model=effective_model, prompt_version=PROMPT_VERSION,
              already_done_chunks=already_done_chunks,
              on_chunk_start=_on_chunk_start, on_chunk_done=_on_chunk_done, on_chunk_failed=_on_chunk_failed,
            )
          )
        finally:
          shutil.rmtree(work_dir, ignore_errors=True)
        raw_text = None
      else:
        contents, input_tokens, output_tokens, thinking_tokens, raw_text = await gemini_clipper.detect_contents(
          lowres, platform, channel_name, video_title, range_duration, audio_language=audio_language,
          thinking_level=effective_thinking_level,
        )
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      await clipper_store.step_failed(source_id, "gemini", err.code, err.message)
      if isinstance(err, ClipperError) and err.is_payment_exhausted:
        await budget.handle_billing_exhausted(err)
      raise err

    # Run history: gemini_raw_text is overwritten by the next call, so each call also has its own row to
    # compare raw answers. In chunked mode there is one row per slice, already written above; here each
    # merged content is tagged with the run of the slice it came from.
    if chunk_results is not None:
      run_id_by_chunk: dict[int, str] = {r["chunk_index"]: r["run_id"] for r in chunk_results}
      # dedupe_overlapping_contents returns the SAME dict objects as the slices, so identity is enough to
      # find which slice produced a kept content.
      chunk_of_id = {id(item): r["chunk_index"] for r in chunk_results for item in r["contents"]}
      for c in contents:
        chunk_idx = chunk_of_id.get(id(c))
        if chunk_idx is not None:
          c["gemini_run_id"] = run_id_by_chunk[chunk_idx]
      gemini_run_id = None  # no run shared by the whole batch: see gemini_run_id on each content
    else:
      gemini_run_id = await clipper_store.db_insert_gemini_run(
        source_id, raw_text, contents, input_tokens, output_tokens, thinking_tokens,
        effective_model, PROMPT_VERSION, effective_thinking_level,
      )

    # Persisted at once, before recalibration and thumbnails, so a billed call is never lost.
    await clipper_store.update_source(
      source_id,
      gemini_raw_text=raw_text, gemini_contents_raw=Jsonb(contents),
      gemini_model=effective_model, prompt_version=PROMPT_VERSION,
      gemini_input_tokens=input_tokens, gemini_output_tokens=output_tokens, gemini_thinking_tokens=thinking_tokens,
      gemini_tokens=input_tokens + output_tokens + thinking_tokens, gemini_run_id=gemini_run_id,
    )
    await clipper_store.step_done(source_id, "gemini")
    # Its own message as soon as Gemini ends: it runs in parallel with Whisper and each is timed apart.
    await clipper_store.update_source(source_id, message="Gemini : détection terminée.")
    return contents, input_tokens, output_tokens, thinking_tokens, gemini_run_id

  async def _transcribe_and_notify():
    if not transcribe:
      await clipper_store.step_skipped(source_id, "whisper", "transcribe=false — Gemini seul, recalage par silence.")
      return []
    if whisper_resume is not None:
      return whisper_resume

    await clipper_store.step_start(source_id, "whisper")
    try:
      words = await transcribe_service.transcribe_words(audio, language=to_whisper_language(audio_language))
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      await clipper_store.step_failed(source_id, "whisper", err.code, err.message)
      if err.is_payment_exhausted:
        await budget.handle_billing_exhausted(err)
      raise err

    # Persisted at once, like Gemini.
    await clipper_store.update_source(
      source_id, transcript_words_raw=Jsonb(words),
      transcribe_model=llm_mode.model_name(TRANSCRIBE_MODEL), transcribe_minutes=range_duration / 60,
    )
    await clipper_store.step_done(source_id, "whisper")
    await clipper_store.update_source(source_id, message="Whisper : transcription terminée.")
    return words

  gemini_result, transcribe_result = await asyncio.gather(
    _gemini_and_reset(),
    _transcribe_and_notify(),
    return_exceptions=True,
  )

  if isinstance(gemini_result, BaseException) and not isinstance(gemini_result, asyncio.CancelledError):
    raise gemini_result

  if isinstance(transcribe_result, BaseException) and not isinstance(transcribe_result, asyncio.CancelledError):
    raise transcribe_result

  contents, input_tokens, output_tokens, thinking_tokens, gemini_run_id = gemini_result
  words = transcribe_result
  return contents, input_tokens, output_tokens, thinking_tokens, words, gemini_run_id
