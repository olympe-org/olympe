"""Server-side scene validation: all errors are returned at once, each with its field path.

`parse_scene`: structure (Pydantic) then the semantic rules below; raises SceneValidationError. The
`_check_*` functions are pure and only collect SceneIssue."""
from typing import Iterator, Optional

from pydantic import ValidationError

from .constants import (
  CROP_ASPECT_TOLERANCE, DEFAULT_SOURCE_ASPECT, DEST_ASPECT_TOLERANCE, FREE_SHAPE, MIN_SLOT_WIDTH_PX, SHAPE_RATIOS,
)
from .errors import SceneIssue, SceneValidationError
from .fonts import FONTS
from .limits import SceneLimits
from .pydantic_errors import issues_from_validation_error
from .geometry import apply_side_margins, rect_px, slot_ratio
from .scene import Canvas, Clip, RankedList, Rect, Scene, SubtitleTrack, TextDest, TextElement, UrlSource
from .timing import clip_duration, total_duration, transition_seconds
from .variables import literal_length, unknown_variables

_EPSILON = 1e-6


def parse_scene(
  payload: dict, limits: SceneLimits, source_aspects: Optional[dict[int, float]] = None,
) -> Scene:
  """The validated scene, or SceneValidationError with every error.

  source_aspects: REAL width/height of some clips' sources (index -> ratio) when known, else
  DEFAULT_SOURCE_ASPECT."""
  try:
    scene = Scene.model_validate(payload)
  except ValidationError as e:
    raise SceneValidationError(issues_from_validation_error(e))
  issues = validate_scene(scene, limits, source_aspects)
  if issues:
    raise SceneValidationError(issues)
  return scene


def validate_scene(
  scene: Scene, limits: SceneLimits, source_aspects: Optional[dict[int, float]] = None,
) -> list[SceneIssue]:
  aspects = source_aspects or {}
  issues: list[SceneIssue] = []
  issues += _check_canvas(scene, limits)
  issues += _check_limits(scene, limits)
  issues += list(_check_texts("texts", scene.texts, limits, clip=None))
  issues += _check_subtitles(scene)
  issues += _check_video_margin(scene)
  issues += _check_watermark(scene)
  for index, clip in enumerate(scene.timeline):
    issues += list(_check_clip(f"timeline[{index}]", index, clip, scene, limits, aspects.get(index)))
  for index, component in enumerate(scene.components):
    issues += list(_check_ranked_list(f"components[{index}]", component, scene, limits))
  issues += _check_unique([c.id for c in scene.components], "components", "id de composant")
  return issues


# ── Canvas and global limits ──────────────────────────────────────────────

def _check_canvas(scene: Scene, limits: SceneLimits) -> list[SceneIssue]:
  issues = []
  canvas = scene.canvas
  if (canvas.width, canvas.height) not in limits.canvas_formats:
    allowed = ", ".join(f"{w}x{h}" for w, h in limits.canvas_formats)
    issues.append(SceneIssue("canvas", f"Format {canvas.width}x{canvas.height} non autorisé (autorisés : {allowed})."))
  if canvas.fps not in limits.canvas_fps:
    issues.append(SceneIssue("canvas.fps", f"{canvas.fps} im/s non autorisé (autorisés : {list(limits.canvas_fps)})."))
  return issues


def _check_limits(scene: Scene, limits: SceneLimits) -> list[SceneIssue]:
  issues = []
  if len(scene.timeline) > limits.max_clips:
    issues.append(SceneIssue("timeline", f"Trop de clips ({len(scene.timeline)}, maximum {limits.max_clips})."))
  if len(scene.texts) > limits.max_global_texts:
    issues.append(SceneIssue("texts", f"Trop de textes globaux ({len(scene.texts)}, maximum {limits.max_global_texts})."))
  if all(clip_duration(c) > 0 for c in scene.timeline):
    duration = total_duration(scene)
    if duration > limits.max_total_seconds:
      issues.append(SceneIssue(
        "timeline", f"Vidéo trop longue ({duration:.1f} s, maximum {limits.max_total_seconds:.0f} s).",
      ))
  return issues


# ── Video margin and watermark ───────────────────────────────────────────────

def _check_video_margin(scene: Scene) -> list[SceneIssue]:
  margin, canvas = scene.video_margin, scene.canvas
  if not (margin.left or margin.right):
    return []
  if scene.background.type != "color":
    return [SceneIssue(
      "video_margin", "La marge de la vidéo n'est possible qu'avec un fond de couleur (le fond est flou). "
                      "Choisis un fond de couleur ou remets les marges à 0.",
    )]
  if margin.left + margin.right >= canvas.width:
    return [SceneIssue("video_margin", f"Les marges (gauche + droite) doivent rester inférieures à la largeur du canevas ({canvas.width} px).")]
  issues = []
  for index, clip in enumerate(scene.timeline):
    for slot_index, slot in enumerate(clip.slots):
      dest = rect_px(slot.dest, canvas, even=True)
      ratio = slot_ratio(slot.shape, slot.dest, canvas)
      if apply_side_margins(dest, canvas.width, margin.left, margin.right, ratio).w < MIN_SLOT_WIDTH_PX:
        issues.append(SceneIssue(f"timeline[{index}].slots[{slot_index}].dest", "Les marges ne laissent plus de place à la vidéo."))
  return issues


def _check_watermark(scene: Scene) -> list[SceneIssue]:
  if scene.watermark.enabled and not scene.watermark.text.strip():
    return [SceneIssue("watermark.text", "Le filigrane est activé : indique son texte.")]
  return []


# ── Geometry ────────────────────────────────────────────────────────────────

def _check_rect(path: str, rect: Rect) -> list[SceneIssue]:
  issues = []
  if rect.x + rect.w > 1 + _EPSILON:
    issues.append(SceneIssue(path, "La zone dépasse à droite (x + w > 1)."))
  if rect.y + rect.h > 1 + _EPSILON:
    issues.append(SceneIssue(path, "La zone dépasse en bas (y + h > 1)."))
  return issues


def _check_text_dest(path: str, dest: TextDest) -> list[SceneIssue]:
  if dest.x + dest.w > 1 + _EPSILON:
    return [SceneIssue(path, "La zone du texte dépasse à droite (x + w > 1).")]
  return []


def _check_font(path: str, font: str) -> list[SceneIssue]:
  if font not in FONTS:
    return [SceneIssue(path, f"Police inconnue « {font} » (disponibles : {', '.join(FONTS)}).")]
  return []


def _check_crop(path: str, shape: str, crop: Rect, expected: float, source_aspect: float,
                source_known: bool) -> list[SceneIssue]:
  """The crop, in source pixels, must have the shape's ratio (`expected`; that of `dest` for the free
  shape). Checked on the real source ratio when known, else assuming 16:9 (rendering checks again)."""
  crop_ratio = (crop.w * source_aspect) / crop.h
  if abs(crop_ratio - expected) / expected > CROP_ASPECT_TOLERANCE:
    basis = f"source de ratio {source_aspect:.3f}" if source_known else "source supposée 16:9"
    target = "de la zone (forme libre)" if shape == FREE_SHAPE else f"de la forme {shape}"
    return [SceneIssue(
      path, f"Le recadrage n'a pas le ratio {target} : {crop_ratio:.3f} en pixels de la source "
            f"({basis}), attendu {expected:.3f}.",
    )]
  return []


def _check_dest(path: str, shape: str, dest: Rect, canvas: Canvas) -> list[SceneIssue]:
  """The display area, in canvas pixels, must have the shape's ratio, otherwise the engine would fill it
  (cover) and silently cut what the crop had chosen. The free shape takes any ratio above a minimum size."""
  width_px, height_px = dest.w * canvas.width, dest.h * canvas.height
  if shape == FREE_SHAPE:
    if min(width_px, height_px) < MIN_SLOT_WIDTH_PX:
      return [SceneIssue(path, f"La zone est trop petite : {width_px:.0f}×{height_px:.0f} px "
                               f"(minimum {MIN_SLOT_WIDTH_PX} px par côté).")]
    return []
  ratio, expected = width_px / height_px, SHAPE_RATIOS[shape]
  if abs(ratio - expected) / expected <= DEST_ASPECT_TOLERANCE:
    return []
  fixes = []
  height_for_width = dest.w * canvas.width / expected / canvas.height
  width_for_height = dest.h * canvas.height * expected / canvas.width
  if height_for_width <= 1 + _EPSILON:
    fixes.append(f"h = {height_for_width:.6f} avec w = {dest.w:g}")
  if width_for_height <= 1 + _EPSILON:
    fixes.append(f"w = {width_for_height:.6f} avec h = {dest.h:g}")
  hint = f" Pour la corriger : {' ou '.join(fixes)}." if fixes else ""
  return [SceneIssue(
    path, f"La zone n'a pas le ratio de la forme {shape} : {width_px:.0f}×{height_px:.0f} px sur le canevas "
          f"(ratio {ratio:.3f}), attendu {expected:.3f}.{hint}",
  )]


# ── Texts ─────────────────────────────────────────────────────────────────

def _check_text_content(path: str, text: str, limits: SceneLimits) -> list[SceneIssue]:
  issues = []
  unknown = unknown_variables(text)
  if unknown:
    issues.append(SceneIssue(path, f"Variable(s) inconnue(s) : {', '.join(unknown)}."))
  if literal_length(text) > limits.max_text_length:
    issues.append(SceneIssue(path, f"Texte trop long (maximum {limits.max_text_length} caractères)."))
  return issues


def _check_texts(
  path: str, texts: list[TextElement], limits: SceneLimits, clip: Optional[Clip],
) -> Iterator[SceneIssue]:
  yield from _check_unique([t.id for t in texts], path, "id de texte")
  yield from _check_below(path, texts)
  for index, text in enumerate(texts):
    item = f"{path}[{index}]"
    yield from _check_text_content(f"{item}.text", text.text, limits)
    yield from _check_text_dest(f"{item}.dest", text.dest)
    yield from _check_font(f"{item}.style.font", text.style.font)
    if text.animation.type == "typewriter" and literal_length(text.text) > limits.max_typewriter_chars:
      yield SceneIssue(f"{item}.animation", f"Typewriter limité à {limits.max_typewriter_chars} caractères.")
    timing = text.timing
    if timing.type == "range":
      if timing.end <= timing.start:
        yield SceneIssue(f"{item}.timing", "La fin doit être après le début.")
      elif clip is not None and timing.start >= clip_duration(clip):
        yield SceneIssue(f"{item}.timing", "Le texte commence après la fin du clip.")


def _check_below(path: str, texts: list[TextElement]) -> Iterator[SceneIssue]:
  """`below.id` names another text of the same list, without any loop."""
  by_id = {t.id: t for t in texts}
  for index, text in enumerate(texts):
    if text.below is None:
      continue
    where = f"{path}[{index}].below.id"
    if text.below.id == text.id:
      yield SceneIssue(where, "Un texte ne peut pas être placé sous lui-même.")
      continue
    if text.below.id not in by_id:
      yield SceneIssue(where, f"Aucun texte « {text.below.id} » dans la même liste.")
      continue
    seen, current = [text.id], by_id[text.below.id]
    while current is not None:
      if current.id in seen:
        if current.id == text.id:   # reported on the members of the loop only
          yield SceneIssue(where, f"Placement en boucle : {' → '.join([*seen, current.id])}.")
        break
      seen.append(current.id)
      current = by_id.get(current.below.id) if current.below is not None else None


def _check_unique(values: list[str], path: str, label: str) -> list[SceneIssue]:
  seen, issues = set(), []
  for value in values:
    if value in seen:
      issues.append(SceneIssue(path, f"{label.capitalize()} en double : « {value} »."))
    seen.add(value)
  return issues


# ── Subtitles ───────────────────────────────────────────────────────────────

def _check_subtitles(scene: Scene) -> list[SceneIssue]:
  issues = []
  for index, track in enumerate(scene.subtitles):
    path = f"subtitles[{index}]"
    issues += _check_rect(f"{path}.zone", track.zone)
    issues += _check_font(f"{path}.style.font", track.style.font)
    issues += _check_subtitle_mode_options(path, track)
  return issues


def _check_subtitle_mode_options(path: str, track: SubtitleTrack) -> list[SceneIssue]:
  """Settings incompatible with the mode are refused rather than silently ignored."""
  issues = []
  if track.words_per_group != 1 and track.mode != "word_reveal":
    issues.append(SceneIssue(
      f"{path}.words_per_group", f"Ne s'applique qu'au mode word_reveal (mode actuel : {track.mode}).",
    ))
  if track.highlight_style.type == "box" and track.mode not in ("active_word", "word_reveal"):
    issues.append(SceneIssue(
      f"{path}.highlight_style.type",
      f"La pastille (box) n'existe qu'en modes active_word et word_reveal (mode actuel : {track.mode}) ; "
      "pour un fond derrière la ligne entière, utilise line_box.",
    ))
  return issues


# ── Clips ───────────────────────────────────────────────────────────────────

def _check_clip(
  path: str, index: int, clip: Clip, scene: Scene, limits: SceneLimits, source_aspect: Optional[float],
) -> Iterator[SceneIssue]:
  duration = clip_duration(clip)
  if duration <= 0:
    yield SceneIssue(f"{path}.source", "La fin de l'extrait doit être après son début.")
  for slot_index, slot in enumerate(clip.slots):
    slot_path = f"{path}.slots[{slot_index}]"
    yield from _check_rect(f"{slot_path}.dest", slot.dest)
    yield from _check_rect(f"{slot_path}.crop", slot.crop)
    yield from _check_dest(f"{slot_path}.dest", slot.shape, slot.dest, scene.canvas)
    yield from _check_crop(
      f"{slot_path}.crop", slot.shape, slot.crop, slot_ratio(slot.shape, slot.dest, scene.canvas),
      source_aspect or DEFAULT_SOURCE_ASPECT, source_aspect is not None,
    )
  if len(clip.texts) > limits.max_clip_texts:
    yield SceneIssue(f"{path}.texts", f"Trop de textes pour ce clip ({len(clip.texts)}, maximum {limits.max_clip_texts}).")
  yield from _check_texts(f"{path}.texts", clip.texts, limits, clip=clip)
  yield from _check_clip_subtitles(path, clip, scene)
  yield from _check_transition(path, index, clip, scene)
  for field in ("title", "subtitle"):
    value = getattr(clip, field)
    if value:
      yield from _check_text_content(f"{path}.{field}", value, limits)


def _check_clip_subtitles(path: str, clip: Clip, scene: Scene) -> Iterator[SceneIssue]:
  if not clip.subtitles_enabled:
    return
  if not scene.subtitles:
    yield SceneIssue(f"{path}.subtitles_enabled", "Sous-titres activés sans piste de sous-titres dans la scène.")
  if isinstance(clip.source, UrlSource):
    yield SceneIssue(
      f"{path}.subtitles_enabled", "Les sous-titres ne sont disponibles que pour les extraits du clipper (source « moment »).",
    )


def _check_transition(path: str, index: int, clip: Clip, scene: Scene) -> Iterator[SceneIssue]:
  explicit = clip.transition_in is not None
  if explicit and clip.transition_in.type == "cut":
    return
  if index == 0:
    if explicit:
      yield SceneIssue(f"{path}.transition_in", "Le premier clip ne peut pas avoir de transition d'entrée.")
    return
  overlap = transition_seconds(clip, is_first=False, scene_transition=scene.transition)
  if overlap <= 0:
    return
  previous = scene.timeline[index - 1]
  if overlap >= clip_duration(clip) or overlap >= clip_duration(previous):
    # A scene-level fade: the error points at the setting to fix, not at a clip that has none of its own.
    yield SceneIssue(f"{path}.transition_in" if explicit else "transition.duration",
                     "Le fondu est plus long que l'un des deux clips qu'il relie.")


# ── Ranked list ─────────────────────────────────────────────────────────────

def _check_ranked_list(path: str, component: RankedList, scene: Scene, limits: SceneLimits) -> Iterator[SceneIssue]:
  yield from _check_rect(f"{path}.zone", component.zone)
  if component.rank_gap is not None and component.rank_gap >= component.zone.w:
    yield SceneIssue(f"{path}.rank_gap", "L'écart entre repère et titre est plus large que la zone.")
  if component.rank_gap is None and component.rank_column_width >= component.zone.w:
    yield SceneIssue(f"{path}.rank_column_width", "La colonne des rangs est plus large que la zone.")
  for style_name in ("rank_style", "title_style", "subtitle_style"):
    style = getattr(component, style_name)
    if style is not None:
      yield from _check_font(f"{path}.{style_name}.font", style.font)

  if component.from_clips and component.items:
    yield SceneIssue(f"{path}.items", "Avec from_clips, les items sont déduits des extraits : laisse la liste vide.")
  linked: set[int] = set()
  teasers = 0
  for item_index, item in enumerate([] if component.from_clips else component.items):
    item_path = f"{path}.items[{item_index}]"
    for field in ("rank", "title", "subtitle"):
      value = getattr(item, field)
      if value is not None:
        yield from _check_text_content(f"{item_path}.{field}", value, limits)
    for style_name in ("rank_style", "title_style", "subtitle_style"):
      style = getattr(item, style_name)
      if style is not None:
        yield from _check_font(f"{item_path}.{style_name}.font", style.font)
    if item.clip is None:
      teasers += 1
    elif item.clip >= len(scene.timeline):
      yield SceneIssue(f"{item_path}.clip", f"Clip {item.clip} inexistant (la timeline en compte {len(scene.timeline)}).")
    elif item.clip in linked:
      yield SceneIssue(f"{item_path}.clip", f"Le clip {item.clip} est déjà lié à un autre item.")
    else:
      linked.add(item.clip)

  if teasers > 1:
    yield SceneIssue(f"{path}.items", "Un seul item teaser (sans clip) est autorisé.")
  if teasers and component.teaser_seconds is None:
    yield SceneIssue(f"{path}.teaser_seconds", "Un item teaser exige teaser_seconds.")
  if component.teaser_seconds is not None and all(clip_duration(c) > 0 for c in scene.timeline):
    if component.teaser_seconds >= total_duration(scene):
      yield SceneIssue(f"{path}.teaser_seconds", "Le teaser dure plus longtemps que la vidéo.")
