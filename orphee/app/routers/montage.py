"""Montage: configuration, presets, fonts and scene validation.

These endpoints never return costs or tokens. Fonts are public: the front loads them with
@font-face, which cannot send an Authorization header."""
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

from .. import config
from .. import credit_costs, downloads, user_settings
from . import video as video_router
from ..auth import require_auth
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
from ..projects import constants as project_constants
from ..http_errors import http_error
from ..services.clipper_errors import ClipperError
from ..storage import overage, quota
from ..storage.settings import load_policy
from ..videos import store as videos_store
from ..videos.constants import DEFAULT_SHARE_DURATION, SHARE_DURATIONS

router = APIRouter()

PREVIEW_MEDIA_TYPE = "image/png"
_preview_slots = asyncio.Semaphore(config.MONTAGE_PREVIEW_CONCURRENCY)

FONT_MEDIA_TYPE = "font/ttf"

def raise_montage_error(err: ClipperError) -> None:
  raise http_error(err)


@router.get("/config")
async def get_montage_config(user: dict = Depends(require_auth)):
  """Everything the front needs to build, preview and VALIDATE UPSTREAM a scene or a project: formats,
  limits, fonts, subtitle modes, presets, project limits, sharing, and — specific to the caller — their
  space, pinned videos, default watermark and the credit cost of an analysis.

  Under `videos`, `retention_days` is how long clips and montages are kept, `download_retention_days` how long downloads are.

  Exact shape and example: orphee/docs/montage_scene_v1.md ("GET /montage/config")."""
  limits = await load_limits()
  policy = await load_policy()
  user_id = str(user["id"])
  quota_bytes = quota.effective_quota_bytes(user, policy)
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
    "montage_rules": {
      "compilation": {"min": 1, "max": limits.max_clips},
      "ranking": {"min": config.MONTAGE_RANKING_MIN_CLIPS, "max": limits.max_clips},
      "vertical_warning_seconds": config.MONTAGE_VERTICAL_WARNING_SECONDS,
      "default_passage_seconds": config.MONTAGE_DEFAULT_PASSAGE_SECONDS,
    },
    "supported_sources": config.SUPPORTED_SOURCES,
    "shapes": constants.SHAPE_RATIOS,
    "animations": {name: constants.DEFAULT_ANIMATION_SECONDS[name] for name in constants.ANIMATION_TYPES},
    "variables": list(constants.VARIABLES),
    "fonts": [
      {"key": key, "family": font_family(key)[0], "url": f"/montage/fonts/{key}"} for key in FONTS
    ],
    "user_settings": await user_settings.get_settings_or_defaults(user),  # the caller's default watermark and theme
    "scene_options": {
      "video_margin": {"max_px": constants.MAX_VIDEO_MARGIN_PX, "requires_background": "color"},
      "transition": {"max_seconds": constants.MAX_TRANSITION_SECONDS, "default_seconds": constants.DEFAULT_FADE_SECONDS},
      "watermark": {
        "position": "bottom-left", "font": constants.WATERMARK_FONT, "size": constants.WATERMARK_SIZE,
        "margin_x": constants.WATERMARK_MARGIN_X, "margin_bottom": constants.WATERMARK_MARGIN_BOTTOM,
        "max_width": constants.WATERMARK_MAX_WIDTH, "max_length": constants.MAX_WATERMARK_LENGTH,
        "default_opacity_pct": constants.WATERMARK_DEFAULT_OPACITY_PCT,
      },
      "decoration": {
        "types": list(constants.DECORATION_TYPES), "default_line_height": constants.DEFAULT_TITLE_LINE_HEIGHT,
        "default_accent": constants.DEFAULT_ACCENT_COLOR, "default_accent_text": constants.DEFAULT_ACCENT_TEXT_COLOR,
      },
      "free_shape": constants.FREE_SHAPE,
      "rank_marker": {"max_length": constants.MAX_RANK_MARKER_LENGTH, "default": "{place}" + constants.DEFAULT_RANK_MARKER_SUFFIX},
    },
    "download": {
      "qualities": list(downloads.QUALITIES), "default_quality": downloads.DEFAULT_QUALITY,
      "max_full_seconds": config.DOWNLOAD_MAX_FULL_SECONDS,
      "max_total_seconds": config.DOWNLOAD_MAX_TOTAL_SECONDS,
      "max_active_per_user": await video_router.max_active_downloads(),
    },
    "subtitle_modes": list(constants.SUBTITLE_MODES),
    "max_subtitle_tracks": constants.MAX_SUBTITLE_TRACKS,
    "presets": [
      {"id": p.id, "name": p.name, "description": p.description, "category": p.category} for p in load_presets()
    ],
    "projects": {
      "types": list(project_constants.TYPES),
      "steps": list(project_constants.STEPS),
      "state_schema_version": project_constants.STATE_SCHEMA_VERSION,
      "limits": {
        "max_projects": config.PROJECT_MAX_PER_USER,
        "max_sources": config.PROJECT_MAX_SOURCES,
        "max_selections": config.PROJECT_MAX_SELECTIONS,
        "max_segments_per_selection": config.PROJECT_MAX_SEGMENTS,
        "max_title_length": config.PROJECT_TITLE_MAX_LENGTH,
        "max_state_bytes": config.PROJECT_STATE_MAX_BYTES,
        "max_scene_bytes": config.PROJECT_SCENE_MAX_BYTES,
      },
    },
    "analysis": {"credits_per_minute": await credit_costs.cost_of("analysis"), "max_range_seconds": config.CLIPPER_MAX_ANALYSIS_SECONDS},
    "videos": {
      "retention_days": policy.render_ttl_days,              # clips and montages
      "download_retention_days": policy.downloads.ttl_days,  # downloads
      "media_url_ttl_hours": policy.media_url_ttl_hours,
      "share": {"durations": list(SHARE_DURATIONS), "default": DEFAULT_SHARE_DURATION, "url_pattern": f"{config.APP_URL.rstrip('/')}/v/{{token}}"},
    },
    # The caller's own numbers: enough to grey out a button before an error comes back.
    "user": {
      "storage_used_bytes": await quota.used_bytes(user_id),
      "storage_quota_bytes": quota_bytes or None,
      "over_quota_since": user.get("storage_over_since"), "eviction_at": overage.eviction_at(user),
      "pinned_count": await videos_store.count_pinned(user_id),
      "pinned_max": policy.max_pinned_videos,
      "daily_render_limit": quota.effective_daily_limit(user, policy) or None,
      "renders_today": await quota.renders_today(user_id),
    },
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
  """200 if the scene is valid, else 422 SCENE_INVALID with the errors."""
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
  """A PNG of the scene at `at` seconds from the same engine as the final video, without subtitles
  (they depend on the transcription made at render time)."""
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
    # URL-encoded JSON, since headers cannot hold accents.
    headers={"X-Montage-Warnings": urllib.parse.quote(json.dumps(list(plan.warnings), ensure_ascii=False))},
    background=BackgroundTask(shutil.rmtree, work_dir, ignore_errors=True),
  )
