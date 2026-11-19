import asyncio
import os

import openai

from ..config import OPENAI_API_KEY, TRANSCRIBE_MODEL, WHISPER_CALL_TIMEOUT_SECONDS
from .clipper_errors import ClipperError, map_ai_error

# Limite API OpenAI pour l'upload d'un fichier audio.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_SAFETY_MARGIN = 0.85  # marge sous la limite, l'estimation du débit n'est qu'approximative


async def transcribe_words(audio_path: str, language: str | None = None) -> list[dict]:
  """Transcrit un fichier audio en liste de mots avec leurs timestamps.

  Isolé derrière cette fonction (entrée = chemin audio, sortie = liste de
  mots) pour pouvoir changer de modèle/fournisseur sans toucher au reste du
  pipeline — whisper-1 est le seul modèle OpenAI à donner des timestamps par
  mot aujourd'hui, mais il est annoncé en dépréciation (26/02/2027).

  language : indice ISO-639-1 (ex. "fr") pour accélérer/fiabiliser la
  reconnaissance — optionnel, Whisper détecte la langue sans lui.
  """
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
    # Filet de sécurité (brief phase A, résistance, suite, 2026-11-18) —
    # asyncio.to_thread() ne peut pas être interrompu de force ; ce filet
    # débloque l'appelant plutôt que d'attendre indéfiniment.
    raise ClipperError("AI_UNAVAILABLE", f"Whisper n'a pas répondu dans le délai ({WHISPER_CALL_TIMEOUT_SECONDS}s).")

  raw_words = getattr(response, "words", None) or []
  return [
    {"word": w.word, "start": offset_seconds + w.start, "end": offset_seconds + w.end}
    for w in raw_words
  ]


def _call_openai(audio_path: str, language: str | None = None):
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
