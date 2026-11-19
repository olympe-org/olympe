"""Sondage des fichiers vidéo (ffprobe) — dimensions, audio, durée."""
import asyncio
import json
from dataclasses import dataclass
from typing import Optional

from ..services.clipper_errors import ClipperError
from .plan import ClipMedia


@dataclass(frozen=True)
class ProbeResult:
  width: int
  height: int
  duration: float
  has_audio: bool


async def probe(path: str) -> ProbeResult:
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
    "-of", "json", path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
  )
  stdout, stderr = await process.communicate()
  if process.returncode != 0:
    raise ClipperError("SOURCE_FILE_CORRUPT", f"Fichier vidéo illisible ({path}) : {stderr.decode(errors='replace').strip()[-200:]}")
  return parse_probe(json.loads(stdout.decode() or "{}"), path)


def parse_probe(data: dict, path: str) -> ProbeResult:
  streams = data.get("streams") or []
  video: Optional[dict] = next((s for s in streams if s.get("codec_type") == "video"), None)
  if video is None or not video.get("width") or not video.get("height"):
    raise ClipperError("SOURCE_FILE_CORRUPT", f"Aucun flux vidéo dans {path}.")
  try:
    duration = float((data.get("format") or {}).get("duration") or 0.0)
  except ValueError:
    duration = 0.0
  return ProbeResult(
    width=int(video["width"]), height=int(video["height"]), duration=duration,
    has_audio=any(s.get("codec_type") == "audio" for s in streams),
  )


async def clip_media(path: str) -> ClipMedia:
  info = await probe(path)
  return ClipMedia(path=path, width=info.width, height=info.height, has_audio=info.has_audio)
