"""Préparation des sources d'un rendu : un fichier par clip, découpé à
[start, end], cadence fixe, audio normalisé — et les variables du clip.

- source `moment` : réutilise le brut local de l'analyse s'il est valide et
  couvre l'extrait ; sinon télécharge seulement le segment (plus une marge)
  en 1080p via le chemin proxy existant ;
- source `url` : chemin d'extraction existant (yt-dlp par plage) ;
- les extraits proches d'une même vidéo partagent un seul téléchargement ;
- un clip déjà préparé et valide (reprise) n'est jamais refait."""
import math
import os
from dataclasses import dataclass
from typing import Optional

from .. import task_queue
from ..config import (
  MONTAGE_SEGMENT_MARGIN_SECONDS, MONTAGE_SEGMENT_MERGE_GAP_SECONDS, MONTAGE_SOURCE_MAX_HEIGHT,
  PI_CIRCUIT_BREAKER_OPEN_SECONDS, YTDLP_PROXY_PLATFORMS,
)
from ..services import ffmpeg, yt_dlp
from ..services.clipper_errors import ClipperError, map_download_error
from ..services.pi_circuit_breaker import record_pi_download_outcome
from ..services.platform import detect_platform
from .clip_context import clip_variables
from .media import clip_media
from .plan import ClipMedia
from .moments import load_owned_moment
from .scene import MomentSource, Scene
from .segments import SegmentRequest, plan_segments
from .captions import BOUND_TOLERANCE_SECONDS
from .translations import moment_texts_in
from .variables import ClipVariables


@dataclass(frozen=True)
class PreparedClip:
  media: ClipMedia
  variables: ClipVariables
  audio_language: Optional[str]
  credit: dict  # {"channel", "url"}


def clip_path(work_dir: str, index: int) -> str:
  return os.path.join(work_dir, "clips", f"clip_{index}.mp4")


async def _is_valid(path: str) -> bool:
  if not os.path.isfile(path):
    return False
  try:
    await ffmpeg.ensure_valid_media(path)
    return True
  except ClipperError:
    return False


async def _local_raw(moment: dict, source: MomentSource) -> Optional[tuple[str, float]]:
  """(brut local, décalage) si le brut de l'analyse couvre l'extrait."""
  path = moment.get("raw_path")
  offset = float(moment.get("requested_start_seconds") or 0.0)
  end = moment.get("requested_end_seconds")
  # Les bornes de l'analyse sont des NUMERIC(10,3) (arrondies à la milliseconde) :
  # un extrait à 849.0168 contre un début stocké 849.017 est bien couvert.
  tolerance = BOUND_TOLERANCE_SECONDS
  covered = source.start >= offset - tolerance and (end is None or source.end <= float(end) + tolerance)
  if moment.get("purged_at") is None and path and covered and await _is_valid(path):
    return path, max(0.0, source.start - offset)
  return None


def _source_url(moment: Optional[dict], scene: Scene, index: int) -> str:
  if moment is not None:
    return moment.get("source_webpage_url") or moment["url"]
  return scene.timeline[index].source.url


async def _download_segment(process_key: str, url: str, start: float, end: float, out_dir: str,
                            audio_language: Optional[str], from_clipper: bool, lease) -> tuple[str, bool]:
  """from_clipper : jamais de repli sur la vidéo entière (une VOD de
  plusieurs heures) si la plage échoue — le montage classique, lui, garde
  le repli historique."""
  platform = detect_platform(url)
  apply_proxy = platform in YTDLP_PROXY_PLATFORMS
  if apply_proxy and lease is not None and not await task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease):
    raise task_queue.TaskRequeueWithoutAttempt(
      "Proxy résidentiel temporairement indisponible (disjoncteur ouvert).", PI_CIRCUIT_BREAKER_OPEN_SECONDS,
    )
  os.makedirs(out_dir, exist_ok=True)
  try:
    path, sections_used = await yt_dlp.download(
      process_key, url, out_dir, start_time=f"{start:.3f}", duration=math.ceil(end - start),
      apply_proxy=apply_proxy, audio_language=audio_language, prefer_h264=True,
      max_height=MONTAGE_SOURCE_MAX_HEIGHT, allow_full_fallback=not from_clipper, label="montage",
    )
  except RuntimeError as e:  # RangeDownloadError comprise
    await record_pi_download_outcome(apply_proxy, ok=False, error_message=str(e))
    raise map_download_error(str(e))
  await record_pi_download_outcome(apply_proxy, ok=True)
  return path, sections_used


async def prepare_clips(scene: Scene, user: dict, work_dir: str, process_key: str, language: Optional[str],
                        lease=None) -> list[PreparedClip]:
  moments = {
    index: await load_owned_moment(clip.source.moment_id, user)
    for index, clip in enumerate(scene.timeline) if isinstance(clip.source, MomentSource)
  }
  sources: dict[int, tuple[str, float]] = {}
  pending: list[SegmentRequest] = []
  for index, clip in enumerate(scene.timeline):
    if await _is_valid(clip_path(work_dir, index)):
      continue
    local = await _local_raw(moments[index], clip.source) if index in moments else None
    if local is not None:
      sources[index] = local
    else:
      pending.append(SegmentRequest(index, _source_url(moments.get(index), scene, index), clip.source.start, clip.source.end))

  segments = plan_segments(pending, MONTAGE_SEGMENT_MARGIN_SECONDS, MONTAGE_SEGMENT_MERGE_GAP_SECONDS)
  for number, segment in enumerate(segments):
    first = segment.clip_indexes[0]
    audio = moments[first].get("audio_language_used") if first in moments else None
    path, sections_used = await _download_segment(
      process_key, segment.url, segment.start, segment.end, os.path.join(work_dir, "segments", str(number)), audio,
      first in moments, lease,
    )
    for index in segment.clip_indexes:
      start = scene.timeline[index].source.start
      sources[index] = (path, start - segment.start if sections_used else start)

  os.makedirs(os.path.join(work_dir, "clips"), exist_ok=True)
  for index, (path, offset) in sources.items():
    clip = scene.timeline[index]
    duration = clip.source.end - clip.source.start
    await ffmpeg.extract_clip(process_key, path, offset, duration, scene.canvas.fps, clip_path(work_dir, index))

  return [await _prepared(scene, index, moments.get(index), work_dir, language) for index in range(len(scene.timeline))]


async def _prepared(scene: Scene, index: int, moment: Optional[dict], work_dir: str,
                    language: Optional[str]) -> PreparedClip:
  media = await clip_media(clip_path(work_dir, index))
  if moment is not None:
    url = moment.get("source_webpage_url") or moment.get("url")
    title = (await moment_texts_in(moment, language))["title"]
    channel, platform, audio = moment.get("channel_name") or "", moment.get("platform"), moment.get("audio_language_used")
  else:
    url = scene.timeline[index].source.url
    info = await _url_info(url)
    title, channel, platform, audio = info.get("title") or "", info.get("channel") or "", detect_platform(url), None
  return PreparedClip(
    media=media, variables=clip_variables(scene, index, title, channel, url, platform),
    audio_language=audio, credit={"channel": channel, "url": url},
  )


async def _url_info(url: str) -> dict:
  try:
    return await yt_dlp.get_video_info(url)
  except RuntimeError:
    return {}  # titre/chaîne indisponibles : variables vides, le rendu continue
