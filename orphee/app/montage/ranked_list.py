"""Composant ranked_list -> groupe de superpositions (le « Top » historique
en primitive générique).

- Items affichés de haut en bas dans l'ordre de la liste, chacun dans un
  créneau de hauteur zone / min(n, N).
- Un item est ACTIF pendant la fenêtre d'affichage de son clip (ou les
  `teaser_seconds` finales pour le teaser) ; son titre apparaît au début de
  cette fenêtre et reste ensuite affiché.
- highlight_active : rang et titre en couleur normale quand l'item est
  actif, en `inactive_color` (opacité réduite) sinon.
- Au-delà de N items, fenêtre glissante : la fenêtre (N créneaux) se cale
  pour garder l'item actif au centre, en glissant à chaque changement ;
  tout ce qui sort de la zone est rogné par le calque du groupe."""
from dataclasses import dataclass

from .constants import RANKED_LIST_INACTIVE_OPACITY, RANKED_LIST_SLIDE_SECONDS, SLIDE_DISTANCE_RATIO
from .geometry import PixelRect, height_px, x_px
from .plan import OverlayGroup, TextOverlay
from .scene import Canvas, RankedItem, RankedList, TextStyle
from .text_layers import (
  PngNamer, aligned_x, animation_seconds, enable_between, fade_in_filter, fade_out_filter, png_spec, slide_expr,
)
from .variables import ClipVariables, resolve

# Sous-titre d'item sans style dédié : taille relative au titre (32/44 dans
# le moteur historique), et écart vertical titre/sous-titre en fraction de
# la hauteur du créneau.
SUBTITLE_SIZE_RATIO = 32 / 44
TITLE_SUBTITLE_GAP_RATIO = 0.04
# Animations du titre utilisables avec une position verticale animée.
_SUPPORTED_TITLE_ANIMATIONS = ("none", "fade", "slide-left")


@dataclass(frozen=True)
class ItemTiming:
  active_start: float
  active_end: float


def item_timings(component: RankedList, clip_windows: list[tuple[float, float]], total: float) -> list[ItemTiming]:
  """Fenêtre active de chaque item. Le teaser démarre `teaser_seconds` avant
  la fin et met fin à l'item qui était actif à ce moment-là."""
  teaser_start = total - component.teaser_seconds if component.teaser_seconds else None
  timings = []
  for item in component.items:
    if item.clip is None:
      timings.append(ItemTiming(teaser_start if teaser_start is not None else total, total))
      continue
    start, end = clip_windows[item.clip]
    if teaser_start is not None and start < teaser_start < end:
      end = teaser_start
    timings.append(ItemTiming(start, end))
  return timings


def window_states(timings: list[ItemTiming], visible: int) -> list[tuple[float, int]]:
  """Suite (instant, premier index visible) — l'item actif reste centré
  dans la fenêtre, bornée aux extrémités de la liste. Vide si tout tient."""
  count = len(timings)
  if count <= visible:
    return []
  order = sorted(range(count), key=lambda i: timings[i].active_start)
  states: list[tuple[float, int]] = []
  for index in order:
    first = min(max(index - visible // 2, 0), count - visible)
    if not states or states[-1][1] != first:
      states.append((timings[index].active_start, first))
  return states


def _y_center_expr(index: int, states: list[tuple[float, int]], slot_h: float) -> str:
  """Centre vertical (dans le calque) de l'item, glissements compris."""
  def y_at(first: int) -> float:
    return (index - first) * slot_h + slot_h / 2

  if not states:
    return f"{y_at(0):.2f}"
  expr = f"{y_at(states[-1][1]):.2f}"
  for position in range(len(states) - 1, 0, -1):
    at, first = states[position]
    before = y_at(states[position - 1][1])
    after = y_at(first)
    moving = f"{before:.2f}+(t-{at:.4f})/{RANKED_LIST_SLIDE_SECONDS:.3f}*({after - before:.2f})"
    expr = f"if(lt(t,{at:.4f}),{before:.2f},if(lt(t,{at + RANKED_LIST_SLIDE_SECONDS:.4f}),{moving},{expr}))"
  return expr


def _visibility_fades(index: int, states: list[tuple[float, int]], visible: int) -> tuple[str, ...]:
  """Fondu d'entrée/sortie quand l'item entre/sort de la fenêtre glissante
  (seulement s'il n'y entre qu'une fois — sinon le rognage suffit)."""
  if not states:
    return ()
  inside = [(at, first <= index < first + visible) for at, first in states]
  changes = [(at, now) for (at, now), (_, before) in zip(inside[1:], inside[:-1]) if now != before]
  entries = [at for at, now in changes if now]
  exits = [at for at, now in changes if not now]
  if len(entries) > 1 or len(exits) > 1 or (entries and exits and exits[0] < entries[0]):
    return ()
  fades = []
  if entries:
    fades.append(fade_in_filter(entries[0], RANKED_LIST_SLIDE_SECONDS))
  if exits:
    fades.append(fade_out_filter(exits[0], RANKED_LIST_SLIDE_SECONDS))
  return tuple(fades)


def _highlighted(make, color: str, inactive_color: str, opacity: float, timing: ItemTiming,
                 total: float, appear_alpha: tuple[str, ...], always_visible: bool) -> list[TextOverlay]:
  """Version active pendant la fenêtre de l'item, version inactive en dehors
  (avant aussi si `always_visible`, comme le rang ; après seulement sinon)."""
  active = make(color, enable_between(timing.active_start, timing.active_end), appear_alpha, opacity)
  if always_visible:
    inactive_enable = f"not({enable_between(timing.active_start, timing.active_end)})"
  elif timing.active_end < total:
    inactive_enable = f"gte(t,{timing.active_end:.4f})"
  else:
    return [active]
  return [active, make(inactive_color, inactive_enable, (), RANKED_LIST_INACTIVE_OPACITY)]


def build_group(component: RankedList, canvas: Canvas, zone: PixelRect, clip_windows: list[tuple[float, float]],
                variables: list[ClipVariables], total: float, default_visible: int,
                namer: PngNamer) -> OverlayGroup:
  visible_limit = component.visible_items or default_visible
  count = len(component.items)
  visible = max(1, min(count, visible_limit))
  slot_h = zone.h / visible
  timings = item_timings(component, clip_windows, total)
  states = window_states(timings, visible)
  overlays: list[TextOverlay] = []
  for index, item in enumerate(component.items):
    values = variables[item.clip] if item.clip is not None else ClipVariables()
    overlays += _item_overlays(
      component, item, values, timings[index], canvas, zone, total, namer,
      center=_y_center_expr(index, states, slot_h), window_alpha=_visibility_fades(index, states, visible),
    )
  return OverlayGroup(zone=zone, overlays=tuple(overlays))


def _item_overlays(component: RankedList, item: RankedItem, values: ClipVariables, timing: ItemTiming,
                   canvas: Canvas, zone: PixelRect, total: float, namer: PngNamer,
                   center: str, window_alpha: tuple[str, ...]) -> list[TextOverlay]:
  rank_text = resolve(item.rank, values).strip()
  title_text = resolve(item.title, values)
  subtitle_text = resolve(item.subtitle, values) if item.subtitle else ""
  column = x_px(component.rank_column_width, canvas) if rank_text else 0
  title_width = zone.w - column
  title_x = aligned_x(column, title_width, component.title_align)
  rank_style = item.rank_style or component.rank_style
  title_style = item.title_style or component.title_style
  subtitle_style = item.subtitle_style or component.subtitle_style or title_style.model_copy(
    update={"size": title_style.size * SUBTITLE_SIZE_RATIO},
  )
  gap = TITLE_SUBTITLE_GAP_RATIO * zone.h
  title_y = f"({center})-overlay_h-{gap / 2:.2f}" if subtitle_text else f"({center})-overlay_h/2"
  subtitle_y = f"({center})+{gap / 2:.2f}"

  overlays: list[TextOverlay] = []
  if rank_text:
    overlays += _rank_overlays(component, rank_text, rank_style, canvas, column or zone.w, center,
                               timing, total, namer, window_alpha)
  overlays += _title_like_overlays(component, title_text, title_style, canvas, title_x, title_y, title_width,
                                   timing, total, namer, window_alpha)
  if subtitle_text:
    overlays += _title_like_overlays(component, subtitle_text, subtitle_style, canvas, title_x, subtitle_y,
                                     title_width, timing, total, namer, window_alpha)
  return overlays


def _rank_overlays(component: RankedList, text: str, style: TextStyle, canvas: Canvas, width: int, center: str,
                   timing: ItemTiming, total: float, namer: PngNamer, window_alpha: tuple[str, ...]) -> list[TextOverlay]:
  y = f"({center})-overlay_h/2"

  def make(color: str, enable: str | None, alpha: tuple[str, ...], opacity: float) -> TextOverlay:
    png = png_spec(namer, text, style, canvas, width, "left", color=color)
    return TextOverlay(png=png, x="0", y=y, enable=enable, alpha_filters=window_alpha + alpha, opacity=opacity)

  if not component.highlight_active:
    return [make(style.color, None, (), style.opacity)]
  return _highlighted(make, style.color, component.inactive_color, style.opacity, timing, total, (), always_visible=True)


def _title_like_overlays(component: RankedList, text: str, style: TextStyle, canvas: Canvas, x: str, y: str,
                         width: int, timing: ItemTiming, total: float, namer: PngNamer,
                         window_alpha: tuple[str, ...]) -> list[TextOverlay]:
  if not text.strip():
    return []
  animation = component.title_animation
  kind = animation.type if animation.type in _SUPPORTED_TITLE_ANIMATIONS else "fade"
  start = timing.active_start
  duration = animation_seconds(animation.model_copy(update={"type": kind}))
  appear_alpha = (fade_in_filter(start, duration),) if kind != "none" else ()
  x_expr = slide_expr(x, start, duration, height_px(SLIDE_DISTANCE_RATIO, canvas), sign=-1) if kind == "slide-left" else x

  def make(color: str, enable: str | None, alpha: tuple[str, ...], opacity: float) -> TextOverlay:
    png = png_spec(namer, text, style, canvas, width, component.title_align, color=color)
    return TextOverlay(png=png, x=x_expr, y=y, enable=enable, alpha_filters=window_alpha + alpha, opacity=opacity)

  if not component.highlight_active:
    return [make(style.color, f"gte(t,{start:.4f})", appear_alpha, style.opacity)]
  return _highlighted(make, style.color, component.inactive_color, style.opacity, timing, total,
                      appear_alpha, always_visible=False)
