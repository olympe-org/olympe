"""Scène validée + médias préparés + variables par clip -> RenderPlan.

Fonction pure (à la lecture des métriques de police près, déterministe) :
aucune exécution, aucun fichier écrit. Les avertissements (agrandissement
excessif d'une couche, recadrage corrigé, typewriter trop long) sont
renvoyés dans le plan, jamais levés comme des erreurs."""
from typing import Optional

from .constants import (
  CROP_ASPECT_TOLERANCE, SHAPE_RATIOS, UPSCALE_WARNING_FACTOR, WATERMARK_FONT, WATERMARK_MARGIN_BOTTOM,
  WATERMARK_MARGIN_X, WATERMARK_MAX_WIDTH, WATERMARK_SIZE,
)
from .geometry import apply_side_margins, cover_scale, crop_aspect, fit_crop_to_shape, height_px, rect_px, x_px
from .limits import SceneLimits
from .plan import BackgroundPlan, ClipMedia, ClipPlan, RenderPlan, SlotLayer, TextOverlay
from .ranked_list import build_group
from .ranking import resolved_component
from .scene import Animation, Clip, Scene, TextElement, TextStyle
from .text_layers import PngNamer, TextPlacement, png_spec, text_overlays
from .timing import clip_duration, clip_windows, display_windows, total_duration
from .variables import ClipVariables, has_variables, resolve


def build_plan(
  scene: Scene, media: list[ClipMedia], variables: list[ClipVariables], limits: SceneLimits,
  subtitles_file: Optional[str] = None, fonts_dir: Optional[str] = None,
) -> RenderPlan:
  warnings: list[str] = []
  windows = clip_windows(scene)
  shown = display_windows(windows)
  total = total_duration(scene)
  namer = PngNamer()

  clips = tuple(
    _clip_plan(index, clip, media[index], scene, windows[index].fade_in, warnings)
    for index, clip in enumerate(scene.timeline)
  )
  groups = tuple(
    build_group(resolved_component(scene, component), scene.canvas, rect_px(component.zone, scene.canvas), shown, variables, total,
                limits.ranked_list_visible_items, namer)
    for component in scene.components
  )
  overlays: list[TextOverlay] = []
  for index, clip in enumerate(scene.timeline):
    for text_index, text in enumerate(clip.texts):
      path = f"timeline[{index}].texts[{text_index}]"
      window = _clip_text_window(text, shown[index], clip_duration(clip), windows[index].start)
      overlays += _placed(text, resolve(text.text, variables[index]), window, scene, namer, limits, path, warnings)
  for text_index, text in enumerate(scene.texts):
    overlays += _global_text(text, f"texts[{text_index}]", scene, shown, variables, total, namer, limits, warnings)

  overlays += _watermark(scene, namer)

  background = (
    BackgroundPlan(blur=True) if scene.background.type == "blur"
    else BackgroundPlan(blur=False, color=scene.background.color)
  )
  return RenderPlan(
    width=scene.canvas.width, height=scene.canvas.height, fps=scene.canvas.fps, duration=total,
    background=background, clips=clips, groups=groups, overlays=tuple(overlays),
    subtitles_file=subtitles_file, fonts_dir=fonts_dir, warnings=tuple(warnings),
  )


# ── Clips et couches ────────────────────────────────────────────────────────

def _clip_plan(index: int, clip: Clip, media: ClipMedia, scene: Scene, fade_in: float, warnings: list[str]) -> ClipPlan:
  source_aspect = media.width / media.height
  slots = []
  for slot_index, slot in enumerate(clip.slots):
    path = f"timeline[{index}].slots[{slot_index}]"
    crop = slot.crop
    expected = SHAPE_RATIOS[slot.shape]
    if media.path is not None and abs(crop_aspect(crop, source_aspect) - expected) / expected > CROP_ASPECT_TOLERANCE:
      crop = fit_crop_to_shape(crop, slot.shape, source_aspect)
      warnings.append(f"{path}.crop : recadrage ajusté au ratio {slot.shape} de la source réelle.")
    dest = rect_px(slot.dest, scene.canvas, even=True)
    if scene.video_margin.left or scene.video_margin.right:
      dest = apply_side_margins(dest, scene.canvas.width, scene.video_margin.left, scene.video_margin.right, slot.shape)
    scale = cover_scale(crop, media.width, media.height, dest)
    if media.path is not None and scale > UPSCALE_WARNING_FACTOR:
      warnings.append(f"{path} : agrandissement x{scale:.1f} (qualité dégradée au-delà de x{UPSCALE_WARNING_FACTOR:.0f}).")
    slots.append(SlotLayer(crop_x=crop.x, crop_y=crop.y, crop_w=crop.w, crop_h=crop.h, dest=dest))
  return ClipPlan(media=media, duration=clip_duration(clip), fade_in=fade_in, volume=clip.audio.volume, slots=tuple(slots))


# ── Textes ──────────────────────────────────────────────────────────────────

def _window(text: TextElement, origin: float, limit_start: float, limit_end: float) -> tuple[float, float]:
  """Fenêtre absolue d'un texte dont le timing est relatif à `origin`,
  bornée à [limit_start, limit_end]."""
  timing = text.timing
  if timing.type == "range":
    start, end = origin + timing.start, origin + timing.end
  elif timing.type == "first_seconds":
    start, end = origin, origin + timing.seconds
  else:
    start, end = limit_start, limit_end
  return max(start, limit_start), min(end, limit_end)


def _clip_text_window(text: TextElement, shown: tuple[float, float], duration: float, clip_start: float) -> tuple[float, float]:
  start, end = _window(text, clip_start, *shown)
  return start, min(end, clip_start + duration)


def _global_text(text: TextElement, path: str, scene: Scene, shown: list[tuple[float, float]],
                 variables: list[ClipVariables], total: float, namer: PngNamer, limits: SceneLimits,
                 warnings: list[str]) -> list[TextOverlay]:
  """Un texte global sans variable = une superposition ; avec variables =
  une par clip, pendant que ce clip est affiché."""
  window = _window(text, 0.0, 0.0, total)
  if not has_variables(text.text):
    return _placed(text, text.text, window, scene, namer, limits, path, warnings)
  overlays = []
  for index, (clip_start, clip_end) in enumerate(shown):
    start, end = max(window[0], clip_start), min(window[1], clip_end)
    overlays += _placed(text, resolve(text.text, variables[index]), (start, end), scene, namer, limits, path, warnings)
  return overlays


def _placed(text: TextElement, resolved: str, window: tuple[float, float], scene: Scene, namer: PngNamer,
            limits: SceneLimits, path: str, warnings: list[str]) -> list[TextOverlay]:
  animation = text.animation
  if animation.type == "typewriter" and len(resolved) > limits.max_typewriter_chars:
    warnings.append(f"{path} : texte trop long pour le typewriter ({len(resolved)} car.), remplacé par un fondu.")
    animation = Animation(type="fade", duration=animation.duration)
  placement = TextPlacement(
    text=resolved, dest=text.dest, style=text.style, animation=animation, start=window[0], end=window[1],
  )
  return text_overlays(placement, scene.canvas, namer)


# ── Watermark ────────────────────────────────────────────────────────────────

def _watermark(scene: Scene, namer: PngNamer) -> list[TextOverlay]:
  """The scene watermark: bottom-left, Montserrat, for the whole video.

  Position and size are fractions of the frame (the WATERMARK_* constants), identical to the front's preview."""
  mark = scene.watermark
  if not mark.enabled or not mark.text.strip():
    return []
  canvas = scene.canvas
  style = TextStyle(font=WATERMARK_FONT, size=WATERMARK_SIZE, color=mark.color, border=0.0, opacity=mark.opacity_pct / 100)
  png = png_spec(namer, mark.text, style, canvas, x_px(WATERMARK_MAX_WIDTH, canvas), "left")
  bottom = height_px(WATERMARK_MARGIN_BOTTOM, canvas)
  return [TextOverlay(png=png, x=str(x_px(WATERMARK_MARGIN_X, canvas)), y=f"{canvas.height - bottom}-overlay_h",
                      enable=None, opacity=style.opacity)]
