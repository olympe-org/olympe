import asyncio
import os

import openai

from .. import llm_mode
from ..config import OPENAI_API_KEY, TRANSCRIBE_MODEL, WHISPER_CALL_TIMEOUT_SECONDS
from . import llm_fake
from .clipper_errors import ClipperError, map_ai_error

# OpenAI's upload limit for an audio file.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_SAFETY_MARGIN = 0.85  # margin under the limit, as the bitrate estimate is approximate


async def transcribe_words(audio_path: str, language: str | None = None) -> list[dict]:
  """Transcribes an audio file into timed words.

  Isolated here (audio path in, words out) so that the model or provider can change without touching
  the pipeline.

  language: optional ISO-639-1 hint; Whisper detects it otherwise."""
  if llm_mode.is_fake():
    # ffprobe is local and free: the canned words cover the real duration of the audio.
    return llm_fake.words(await _probe_duration(audio_path))
  if not OPENAI_API_KEY:
    raise ClipperError("AI_UNAVAILABLE", "Transcription indisponible : OPENAI_API_KEY non configurée.")

  size = os.path.getsize(audio_path)
  if size <= _MAX_UPLOAD_BYTES:
    return await _transcribe_chunk(audio_path, offset_seconds=0.0, language=language)

  duration = await _probe_duration(audio_path)
  chunk_seconds = max(60.0, duration * (_MAX_UPLOAD_BYTES * _SAFETY_MARGIN) / size)

  words: list[dict] = []
  start = 0.0
  chunk_dir = os.path.join(os.path.dirname(audio_path), "transcribe_chunks")
  os.makedirs(chunk_dir, exist_ok=True)
  i = 0
  while start < duration:
    chunk_path = os.path.join(chunk_dir, f"chunk_{i:03d}.mp3")
    await _cut_audio(audio_path, start, chunk_seconds, chunk_path)
    words += await _transcribe_chunk(chunk_path, offset_seconds=start, language=language)
    start += chunk_seconds
    i += 1

  return words


async def _probe_duration(audio_path: str) -> float:
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", audio_path,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, stderr = await process.communicate()
  if process.returncode != 0:
    raise RuntimeError(f"ffprobe a échoué : {stderr.decode().strip()}")
  return float(stdout.decode().strip())


async def _cut_audio(source: str, start: float, duration: float, output_path: str) -> None:
  process = await asyncio.create_subprocess_exec(
    "ffmpeg", "-y", "-ss", str(start), "-t", str(duration), "-i", source,
    "-c", "copy", output_path,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  _, stderr = await process.communicate()
  if process.returncode != 0:
    raise RuntimeError(f"ffmpeg (découpage audio) a échoué : {stderr.decode().strip()[-500:]}")


async def _transcribe_chunk(audio_path: str, offset_seconds: float, language: str | None = None) -> list[dict]:
  try:
    response = await asyncio.wait_for(
      asyncio.to_thread(_call_openai, audio_path, language), timeout=WHISPER_CALL_TIMEOUT_SECONDS,
    )
  except openai.AuthenticationError:
    raise ClipperError("AI_UNAVAILABLE", "Clé API OpenAI invalide.")
  except openai.RateLimitError as e:
    raise map_ai_error(str(e), "OpenAI")
  except openai.APIStatusError as e:
    raise map_ai_error(str(e), "OpenAI")
  except asyncio.TimeoutError:
    # asyncio.to_thread cannot be interrupted: this timeout at least releases the caller.
    raise ClipperError("AI_UNAVAILABLE", f"Whisper n'a pas répondu dans le délai ({WHISPER_CALL_TIMEOUT_SECONDS}s).")

  raw_words = getattr(response, "words", None) or []
  return [
    {"word": w.word, "start": offset_seconds + w.start, "end": offset_seconds + w.end}
    for w in raw_words
  ]


def _call_openai(audio_path: str, language: str | None = None):
  llm_mode.ensure_real_call("OpenAI, transcription")
  client = openai.OpenAI(api_key=OPENAI_API_KEY)
  kwargs = {}
  if language:
    kwargs["language"] = language
  with open(audio_path, "rb") as f:
    return client.audio.transcriptions.create(
      model=TRANSCRIBE_MODEL,
      file=f,
      response_format="verbose_json",
      timestamp_granularities=["word"],
      **kwargs,
    )
