import asyncio
import os
from typing import Awaitable, Callable, Optional

from . import ffmpeg, gemini_clipper
from .clipper_contents import dedupe_overlapping_contents

# Tolérance de comparaison des bornes réelles d'une tranche en cache (brief
# phase A, résistance, suite, 2026-11-18, point 1) — déterministe d'une
# tentative à l'autre (même sonde ffprobe, même fichier), mais une marge
# évite tout faux négatif lié à un arrondi NUMERIC(10,3) en base.
_CHUNK_BOUNDS_TOLERANCE_SECONDS = 0.05

# Analyse par tranches (brief qualité, suite, 2026-11-17) : un appel Gemini
# par tranche plutôt qu'un seul sur la vidéo entière — chaque tranche est
# plus vite traitée, en parallèle, et un échec isolé (quota, timeout) ne
# fait perdre qu'une tranche plutôt que toute l'analyse. Chevauchement entre
# tranches voisines pour qu'aucun moment ne soit à cheval sur une frontière
# sans être entièrement visible dans au moins une tranche.

# Fenêtre de recherche du keyframe réel avant la borne nominale demandée
# (ffmpeg.find_keyframe_at_or_before) — pour la 360p native YouTube, dont
# l'intervalle de keyframe n'est pas sous notre contrôle. Marge de sécurité
# ajoutée à la durée découpée pour que la dérive du début (le keyframe réel
# est <= au nominal) ne fasse jamais manquer la fin de la tranche voulue.
_KEYFRAME_SEARCH_WINDOW_SECONDS = 30.0
_CHUNK_EXTRACTION_SAFETY_MARGIN_SECONDS = 30.0


def compute_chunks(total_duration: float, chunk_seconds: float, overlap_seconds: float) -> list[tuple[float, float]]:
  """Bornes (début, fin) de chaque tranche, en secondes. La dernière tranche
  peut être plus courte que les autres ; si le reste serait plus court que
  le chevauchement lui-même (donc une tranche quasi entièrement redondante
  avec la précédente), on l'absorbe dans la précédente plutôt que de lancer
  un appel Gemini de plus pour presque rien."""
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
  """Une tranche 'done' n'est réutilisable que si elle correspond EXACTEMENT
  à la configuration courante — bornes réelles, modèle, version de prompt,
  thinking_level, langue (brief phase A, résistance, suite, 2026-11-18,
  point 1). Si l'un de ces éléments a changé entre deux tentatives (ex.
  .env modifié entre temps), la tranche est rejouée plutôt que de fusionner
  des résultats produits dans des conditions différentes.

  IMPORTANT (bug réel corrigé, 2026-11-18, source a8a26057) : `gemini_model`/
  `prompt_version`/`thinking_level`/`audio_language` doivent être les
  valeurs EFFECTIVES, déjà résolues — jamais un paramètre brut qui peut
  valoir None avant résolution (ex. thinking_level=None alors que
  "MEDIUM" est réellement utilisé via un défaut serveur). Comparer une
  valeur brute à une valeur déjà résolue et stockée fait toujours échouer
  cette comparaison même quand la configuration est en réalité identique —
  une tranche pourtant valide est alors rejouée pour rien à chaque reprise.
  `detect_contents_chunked` (ci-dessous) doit recevoir ces 4 valeurs déjà
  résolues par l'appelant, PAS des valeurs brutes transmises telles quelles."""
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
  thinking_level: str | None = None,  # DÉJÀ résolu par l'appelant — voir _cached_chunk_is_reusable
  chunk_seconds: float = 600.0, overlap_seconds: float = 180.0, concurrency: int = 3,
  gemini_model: str | None = None, prompt_version: str | None = None,
  already_done_chunks: dict[int, dict] | None = None,
  on_chunk_start: Optional[OnChunkStart] = None,
  on_chunk_done: Optional[OnChunkDone] = None,
  on_chunk_failed: Optional[OnChunkFailed] = None,
) -> tuple[list[dict], int, int, int, list[dict]]:
  """Détection par tranches : une tranche = un appel Gemini, en parallèle
  (borné par `concurrency`). Fusionne les contenus de toutes les tranches
  (décalés à leur position réelle) puis dédoublonne les chevauchements avec
  la même règle qu'un seul appel (meilleur score gagne, voir
  clipper_contents.dedupe_overlapping_contents) — un moment trouvé dans les
  deux tranches qui se chevauchent n'apparaît donc qu'une fois.

  Persistance PAR TRANCHE (brief phase A, résistance, suite, 2026-11-18,
  point 1) : ce module reste sans dépendance DB — `already_done_chunks`
  (chunk_index -> ligne déjà persistée) et les callbacks on_chunk_start/
  done/failed sont fournis par l'appelant (clipper_pipeline.py, seul à
  connaître clipper_store). Une tranche déjà `done` ET dont la config
  correspond exactement (voir _cached_chunk_is_reusable) n'est ni
  retéléchargée/réencodée ni rappelée — lue telle quelle depuis le cache.
  Une tranche dont l'appel est interrompu (process tué) reste visible côté
  admin comme potentiellement facturée (ligne 'started' jamais terminée) —
  voir clipper_store.db_start_gemini_chunk_run.

  Retourne (contents fusionnés+dédoublonnés, tokens entrée/sortie/réflexion
  SOMMÉS sur toutes les tranches — y compris les tranches réutilisées du
  cache, pour un total cohérent avec le coût réel —, [un dict par tranche :
  chunk_index, chunk_start, chunk_end, run_id, input_tokens, output_tokens,
  thinking_tokens, raw_text])."""
  chunks = compute_chunks(total_duration, chunk_seconds, overlap_seconds)
  semaphore = asyncio.Semaphore(max(1, concurrency))
  already_done_chunks = already_done_chunks or {}

  async def _one_chunk(index: int, bounds: tuple[float, float]) -> dict:
    chunk_start, chunk_end = bounds
    chunk_path = os.path.join(work_dir, f"chunk_{index}.mp4")
    async with semaphore:
      # -ss avant -i cale TOUJOURS sur le keyframe <= la borne demandée pour
      # une copie de flux — pour la 360p native YouTube (intervalle de
      # keyframe hors de notre contrôle), ce keyframe peut être situé
      # plusieurs secondes avant chunk_start. On le détermine D'AVANCE par
      # sonde (pas après coup sur le fichier découpé, dont les PTS restent à
      # 0 — voir ffmpeg.extract_chunk/find_keyframe_at_or_before) puis on
      # demande directement cette position exacte à ffmpeg : il n'y a alors
      # plus d'incertitude sur où la découpe démarre réellement. Sondé
      # MÊME pour une tranche potentiellement en cache : léger (lecture de
      # métadonnées, pas de décodage) et nécessaire pour comparer les
      # bornes réelles à celles du cache.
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
