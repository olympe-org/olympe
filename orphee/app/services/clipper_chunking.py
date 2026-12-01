import asyncio
import os
from typing import Awaitable, Callable, Optional

from . import ffmpeg, gemini_clipper
from .clipper_contents import dedupe_overlapping_contents

# Tolerance when comparing the real bounds of a cached slice, against NUMERIC(10,3) rounding.
_CHUNK_BOUNDS_TOLERANCE_SECONDS = 0.05

# Chunked analysis: one Gemini call per slice instead of one for the whole video. Slices are faster,
# run in parallel, and one failure loses only its slice. Neighbours overlap so that every moment is
# fully visible in at least one slice.

# Window searched for the real keyframe before a nominal start (YouTube's 360p keyframe interval is
# not ours). The margin added to the cut length keeps a shifted start from losing the end.
_KEYFRAME_SEARCH_WINDOW_SECONDS = 30.0
_CHUNK_EXTRACTION_SAFETY_MARGIN_SECONDS = 30.0


def compute_chunks(total_duration: float, chunk_seconds: float, overlap_seconds: float) -> list[tuple[float, float]]:
  """(start, end) of each slice, in seconds. A remainder shorter than the overlap is merged into the
  previous slice rather than paying a call for almost nothing."""
  if overlap_seconds >= chunk_seconds:
    raise ValueError("CLIPPER_CHUNK_OVERLAP_SECONDS doit être strictement inférieur à CLIPPER_CHUNK_SECONDS.")
  if total_duration <= chunk_seconds:
    return [(0.0, total_duration)]

  step = chunk_seconds - overlap_seconds
  chunks: list[tuple[float, float]] = []
  start = 0.0
  while start < total_duration:
    end = min(start + chunk_seconds, total_duration)
    chunks.append((start, end))
    if end >= total_duration:
      break
    start += step

  if len(chunks) > 1 and (chunks[-1][1] - chunks[-1][0]) < overlap_seconds:
    prev_start, _ = chunks[-2]
    _, last_end = chunks[-1]
    chunks[-2] = (prev_start, last_end)
    chunks.pop()

  return chunks


def _offset_contents(contents: list[dict], offset: float) -> list[dict]:
  if not offset:
    return contents
  return [
    {**c, "segments": [{**s, "start": s["start"] + offset, "end": s["end"] + offset} for s in c["segments"]]}
    for c in contents
  ]


OnChunkStart = Callable[[int, float, float], Awaitable[str]]
OnChunkDone = Callable[[str, Optional[str], list[dict], int, int, int], Awaitable[None]]
OnChunkFailed = Callable[[str, str], Awaitable[None]]


def _cached_chunk_is_reusable(
  cached: dict, real_start: float, real_end: float,
  gemini_model: str | None, prompt_version: str | None, thinking_level: str | None, audio_language: str | None,
) -> bool:
  """A done slice is only reused if it matches the current configuration EXACTLY: real bounds, model,
  prompt version, thinking level and language. Otherwise results produced under different conditions
  would be merged.

  IMPORTANT: gemini_model, prompt_version, thinking_level and audio_language must be the EFFECTIVE,
  already resolved values. Comparing a raw None with a stored resolved value never matches, which
  would pay for the slice again at every resume. detect_contents_chunked must receive them resolved."""
  if cached.get("gemini_model") != gemini_model:
    return False
  if cached.get("prompt_version") != prompt_version:
    return False
  if cached.get("thinking_level") != thinking_level:
    return False
  if cached.get("audio_language") != audio_language:
    return False
  cached_start = cached.get("chunk_start_seconds")
  cached_end = cached.get("chunk_end_seconds")
  if cached_start is None or cached_end is None:
    return False
  if abs(float(cached_start) - real_start) > _CHUNK_BOUNDS_TOLERANCE_SECONDS:
    return False
  if abs(float(cached_end) - real_end) > _CHUNK_BOUNDS_TOLERANCE_SECONDS:
    return False
  return True


async def detect_contents_chunked(
  source_id: str, lowres_path: str, work_dir: str, platform: str,
  creator: str | None, video_title: str | None, total_duration: float,
  audio_language: str | None = None,
  thinking_level: str | None = None,  # already resolved by the caller, see _cached_chunk_is_reusable
  chunk_seconds: float = 600.0, overlap_seconds: float = 180.0, concurrency: int = 3,
  gemini_model: str | None = None, prompt_version: str | None = None,
  already_done_chunks: dict[int, dict] | None = None,
  on_chunk_start: Optional[OnChunkStart] = None,
  on_chunk_done: Optional[OnChunkDone] = None,
  on_chunk_failed: Optional[OnChunkFailed] = None,
) -> tuple[list[dict], int, int, int, list[dict]]:
  """Chunked detection: one call per slice, in parallel (bounded by `concurrency`). Contents of all
  slices are shifted to their real position, then overlaps are deduplicated like within one call
  (best score wins, clipper_contents.dedupe_overlapping_contents).

  This module has no database dependency: `already_done_chunks` (chunk_index -> persisted row) and
  the on_chunk_start/done/failed callbacks come from the caller. A done slice with a matching
  configuration is neither cut nor sent again. A call interrupted by a killed process stays visible
  to admins as possibly billed (a 'started' row never finished).

  Returns (merged and deduplicated contents, input, output and thinking tokens summed over all slices
  including cached ones, one dict per slice: chunk_index, chunk_start, chunk_end, run_id,
  input_tokens, output_tokens, thinking_tokens, raw_text)."""
  chunks = compute_chunks(total_duration, chunk_seconds, overlap_seconds)
  semaphore = asyncio.Semaphore(max(1, concurrency))
  already_done_chunks = already_done_chunks or {}

  async def _one_chunk(index: int, bounds: tuple[float, float]) -> dict:
    chunk_start, chunk_end = bounds
    chunk_path = os.path.join(work_dir, f"chunk_{index}.mp4")
    async with semaphore:
      # A stream copy with -ss before -i starts on the keyframe at or before the requested time, possibly
      # seconds earlier on YouTube's 360p. The keyframe is probed BEFORE cutting and requested exactly, so
      # the real start is known. Probed even for a cached slice: it is cheap and needed to compare bounds.
      real_start = await ffmpeg.find_keyframe_at_or_before(
        lowres_path, chunk_start, _KEYFRAME_SEARCH_WINDOW_SECONDS,
      )
      duration = min(
        (chunk_end - real_start) + _CHUNK_EXTRACTION_SAFETY_MARGIN_SECONDS,
        total_duration - real_start,
      )
      real_end = real_start + duration

      cached = already_done_chunks.get(index)
      if cached is not None and _cached_chunk_is_reusable(
        cached, real_start, real_end, gemini_model, prompt_version, thinking_level, audio_language,
      ):
        return {
          "chunk_index": index, "chunk_start": real_start, "chunk_end": real_end,
          "contents": cached.get("contents_raw") or [],
          "input_tokens": cached.get("input_tokens") or 0, "output_tokens": cached.get("output_tokens") or 0,
          "thinking_tokens": cached.get("thinking_tokens") or 0, "raw_text": cached.get("raw_text"),
          "run_id": str(cached["id"]),
        }

      run_id = (
        await on_chunk_start(index, real_start, real_end) if on_chunk_start else None
      )
      try:
        await ffmpeg.extract_chunk(source_id, lowres_path, real_start, real_end, chunk_path)
        try:
          contents, input_tokens, output_tokens, thinking_tokens, raw_text = await gemini_clipper.detect_contents(
            chunk_path, platform, creator, video_title, duration,
            audio_language=audio_language, thinking_level=thinking_level,
            chunk_context=(real_start, real_end, total_duration),
          )
        finally:
          try:
            os.remove(chunk_path)
          except OSError:
            pass
      except asyncio.CancelledError:
        raise
      except Exception as e:
        if on_chunk_failed and run_id:
          await on_chunk_failed(run_id, str(e))
        raise

      offset_contents = _offset_contents(contents, real_start)
      if on_chunk_done and run_id:
        await on_chunk_done(run_id, raw_text, offset_contents, input_tokens, output_tokens, thinking_tokens)

    return {
      "chunk_index": index, "chunk_start": real_start, "chunk_end": real_end,
      "contents": offset_contents,
      "input_tokens": input_tokens, "output_tokens": output_tokens, "thinking_tokens": thinking_tokens,
      "raw_text": raw_text, "run_id": run_id,
    }

  chunk_results = await asyncio.gather(*(_one_chunk(i, bounds) for i, bounds in enumerate(chunks)))

  merged: list[dict] = []
  for r in chunk_results:
    merged.extend(r["contents"])
  merged = dedupe_overlapping_contents(merged)

  total_in = sum(r["input_tokens"] for r in chunk_results)
  total_out = sum(r["output_tokens"] for r in chunk_results)
  total_think = sum(r["thinking_tokens"] for r in chunk_results)

  return merged, total_in, total_out, total_think, chunk_results
