"""Montage — configuration, presets, polices et validation de scène.

Aucun coût ni token n'est jamais renvoyé par ces endpoints (aucun n'en
manipule). Les polices sont publiques : le front les charge via @font-face,
sans en-tête d'authentification possible."""
import asyncio
import json
import shutil
import tempfile
import urllib.parse
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from ..auth import require_auth
from ..config import MONTAGE_PREVIEW_CONCURRENCY
from ..montage import constants
from ..montage.errors import SceneValidationError
from ..montage.fonts import FONTS, font_family
from ..montage.limits import load_limits
from ..montage.planner import build_plan
from ..montage.preview import preview_media
from ..montage.preview_inputs import preview_inputs
from ..montage.renderer import render_frame
from ..montage.timing import total_duration
from ..montage.presets import get_preset, load_presets
from ..montage.validation import parse_scene
from ..services.clipper_errors import ClipperError

router = APIRouter()

PREVIEW_MEDIA_TYPE = "image/png"
_preview_slots = asyncio.Semaphore(MONTAGE_PREVIEW_CONCURRENCY)

FONT_MEDIA_TYPE = "font/ttf"

_HTTP_STATUS_FOR_CODE = {
  "SCENE_INVALID": 422,
  "RENDERS_DISABLED": 503,
  "RENDER_LIMIT_REACHED": 429,
  "SOURCE_UNAVAILABLE": 422,
  "PROVIDER_BILLING_EXHAUSTED": 503,
  "BUDGET_CAP_REACHED": 503,
}


def raise_montage_error(err: ClipperError) -> None:
  raise HTTPException(status_code=_HTTP_STATUS_FOR_CODE.get(err.code, 500), detail=err.to_dict())


@router.get("/config")
async def get_montage_config(_user: dict = Depends(require_auth)):
  """Tout ce qu'il faut au front pour construire et prévisualiser une scène."""
  limits = await load_limits()
  return {
    "scene_version": constants.SCENE_VERSION,
    "canvas_formats": [{"width": w, "height": h} for w, h in limits.canvas_formats],
    "canvas_fps": list(limits.canvas_fps),
    "limits": {
      "max_clips": limits.max_clips,
      "max_total_seconds": limits.max_total_seconds,
      "max_global_texts": limits.max_global_texts,
      "max_clip_texts": limits.max_clip_texts,
      "max_text_length": limits.max_text_length,
      "max_typewriter_chars": limits.max_typewriter_chars,
      "ranked_list_visible_items": limits.ranked_list_visible_items,
    },
    "shapes": constants.SHAPE_RATIOS,
    "animations": {name: constants.DEFAULT_ANIMATION_SECONDS[name] for name in constants.ANIMATION_TYPES},
    "variables": list(constants.VARIABLES),
    "fonts": [
      {"key": key, "family": font_family(key)[0], "url": f"/montage/fonts/{key}"} for key in FONTS
    ],
  }


@router.get("/fonts/{key}")
async def get_font_file(key: str):
  entry = FONTS.get(key)
  if entry is None:
    raise HTTPException(status_code=404, detail="Police inconnue.")
  return FileResponse(entry.path, media_type=FONT_MEDIA_TYPE, filename=entry.filename)


@router.get("/presets")
async def list_presets(_user: dict = Depends(require_auth)):
  return [preset.model_dump() for preset in load_presets()]


@router.get("/presets/{preset_id}")
async def get_preset_detail(preset_id: str, _user: dict = Depends(require_auth)):
  preset = get_preset(preset_id)
  if preset is None:
    raise HTTPException(status_code=404, detail="Preset introuvable.")
  return preset.model_dump()


@router.post("/validate")
async def validate_scene_endpoint(payload: dict, _user: dict = Depends(require_auth)):
  """200 si la scène est valide, 422 SCENE_INVALID avec la liste des erreurs sinon."""
  try:
    parse_scene(payload, await load_limits())
  except SceneValidationError as e:
    raise_montage_error(e)
  return {"valid": True}


class PreviewRequest(BaseModel):
  scene: dict
  at: float = Field(ge=0.0)


@router.post("/preview")
async def preview_frame(body: PreviewRequest, user: dict = Depends(require_auth)):
  """Une image PNG de la scène à l'instant `at` (secondes), rendue par le
  même moteur que la vidéo finale — sans sous-titres (ils dépendent de la
  transcription, faite seulement au rendu)."""
  limits = await load_limits()
  try:
    scene = parse_scene(body.scene, limits)
    media, variables = await preview_inputs(scene, user)
  except ClipperError as e:
    raise_montage_error(e)
  at = min(body.at, max(0.0, total_duration(scene) - 1.0 / scene.canvas.fps))
  plan = build_plan(scene, preview_media(scene, media, at), variables, limits)
  work_dir = tempfile.mkdtemp(prefix="montage_preview_")
  output = f"{work_dir}/frame.png"
  try:
    async with _preview_slots:
      await render_frame(plan, f"{work_dir}/overlays", output, at, process_key=f"preview-{uuid.uuid4().hex[:8]}")
  except ClipperError as e:
    shutil.rmtree(work_dir, ignore_errors=True)
    raise_montage_error(e)
  return FileResponse(
    output, media_type=PREVIEW_MEDIA_TYPE,
    # JSON encodé URL (accents interdits dans un en-tête) : decodeURIComponent côté front.
    headers={"X-Montage-Warnings": urllib.parse.quote(json.dumps(list(plan.warnings), ensure_ascii=False))},
    background=BackgroundTask(shutil.rmtree, work_dir, ignore_errors=True),
  )
