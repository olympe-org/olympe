"""ranked_list component -> a group of overlays (the "Top" as a generic primitive).

- Items are shown from top to bottom in list order, each in a slot of height area / min(n, N).
- An item is ACTIVE during its clip's window (the last `teaser_seconds` for the teaser); its title
  appears when that window starts and stays.
- highlight_active: rank and title in normal colour when active, else in `inactive_color` at lower
  opacity.
- Beyond N items a window of N slots scrolls to keep the active item centred; anything outside the
  area is clipped by the group's layer."""
from dataclasses import dataclass, replace
from typing import Optional

from .constants import RANKED_LIST_INACTIVE_OPACITY, RANKED_LIST_SLIDE_SECONDS, SLIDE_DISTANCE_RATIO
from .geometry import PixelRect, height_px, x_px
from .fonts import font_path
from .plan import OverlayGroup, TextOverlay
from .scene import Canvas, RankedItem, RankedList, TextStyle
from .text_layers import (
  PngNamer, aligned_x, animation_seconds, enable_between, even_offset_y, even_x, fade_in_filter, fade_out_filter,
  framed_title, png_spec, slide_expr,
)
from .title_render import TitleSpec, text_width
from .variables import ClipVariables, resolve

# Item subtitle without its own style: size relative to the title, and title-subtitle gap as a
# fraction of the slot height.
SUBTITLE_SIZE_RATIO = 32 / 44
TITLE_SUBTITLE_GAP_RATIO = 0.04
# title animations compatible with an animated vertical position
_SUPPORTED_TITLE_ANIMATIONS = ("none", "fade", "slide-left")


@dataclass(frozen=True)
class ItemTiming:
  active_start: float
  active_end: float


def item_timings(component: RankedList, clip_windows: list[tuple[float, float]], total: float) -> list[ItemTiming]:
  """Active window of each item. The teaser starts `teaser_seconds` before the end and ends the item
  active at that time."""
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
  """(time, first visible index) sequence keeping the active item centred, bounded to the list ends.
  Empty when everything fits."""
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
  """Vertical centre of the item in the layer, slides included."""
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
  """Fade when an item enters or leaves the scrolling window (only if it enters once; otherwise
  clipping is enough)."""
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
  """Active version during the item's window, inactive one outside it (before it too when
  `always_visible`, like the rank; otherwise only after)."""
  active = make(color, enable_between(timing.active_start, timing.active_end), appear_alpha, opacity)
  if always_visible:
    inactive_enable = f"not({enable_between(timing.active_start, timing.active_end)})"
  elif timing.active_end < total:
    inactive_enable = f"gte(t,{timing.active_end:.4f})"
  else:
    return [active]
  return [active, make(inactive_color, inactive_enable, (), RANKED_LIST_INACTIVE_OPACITY)]


def uses_metric_layout(component: RankedList) -> bool:
  """Opt-in: the historical drawing (glyph-box centring) stays for lists using none of these."""
  return component.rank_gap is not None or component.rank_align != "left" or component.title_overflow != "wrap"


@dataclass(frozen=True)
class MetricColumns:
  rank_width: float          # width of the marker column
  title_start: float         # left edge of the titles


def metric_columns(component: RankedList, items: list[tuple[str, TextStyle]], canvas: Canvas,
                   zone_w: int) -> MetricColumns:
  """`items`: (resolved marker, its style) of EVERY place: all titles start at the same x."""
  widest = max(
    (text_width(" ".join(rank.split()), font_path(style.font), max(1, height_px(style.size, canvas)))
     for rank, style in items if rank), default=0.0,
  )
  if component.rank_gap is not None:
    return MetricColumns(widest, widest + component.rank_gap * canvas.width if widest else 0.0)
  column = float(x_px(component.rank_column_width, canvas)) if widest else 0.0
  return MetricColumns(column, column)


def _plain_spec(band_width: float, ellipsis: bool = False, single_line: bool = False) -> TitleSpec:
  # line_height None: the font's own (ascent + descent), so one line is centred by the font metrics.
  return TitleSpec(kind="plain", highlighted=(), accent="0x000000", accent_text="0x000000", line_height=None,
                   band_width=band_width, ellipsis=ellipsis, single_line=single_line)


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
  item_values = [variables[i.clip] if i.clip is not None else ClipVariables() for i in component.items]
  columns = None
  if uses_metric_layout(component):
    columns = metric_columns(component, [
      (resolve(i.rank, v).strip(), i.rank_style or component.rank_style)
      for i, v in zip(component.items, item_values)
    ], canvas, zone.w)
  for index, item in enumerate(component.items):
    values = item_values[index]
    overlays += _item_overlays(
      component, item, values, timings[index], canvas, zone, total, namer,
      center=_y_center_expr(index, states, slot_h), window_alpha=_visibility_fades(index, states, visible),
      columns=columns,
    )
  return OverlayGroup(zone=zone, overlays=tuple(overlays))


def _item_overlays(component: RankedList, item: RankedItem, values: ClipVariables, timing: ItemTiming,
                   canvas: Canvas, zone: PixelRect, total: float, namer: PngNamer,
                   center: str, window_alpha: tuple[str, ...],
                   columns: Optional[MetricColumns] = None) -> list[TextOverlay]:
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
  if columns is not None:
    return _metric_item_overlays(component, canvas, zone, columns, center, gap, timing, total, namer, window_alpha,
                                 (rank_text, rank_style), (title_text, title_style), (subtitle_text, subtitle_style))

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


def _metric_item_overlays(component: RankedList, canvas: Canvas, zone: PixelRect, columns: MetricColumns,
                          center: str, gap: float, timing: ItemTiming, total: float, namer: PngNamer,
                          window_alpha: tuple[str, ...], rank: tuple[str, TextStyle], title: tuple[str, TextStyle],
                          subtitle: tuple[str, TextStyle]) -> list[TextOverlay]:
  """Same states and animations as the historical drawing; the blocks are placed by font metrics:
  the middle of a line box is the middle of the place, for the marker and the title alike."""
  overlays: list[TextOverlay] = []
  rank_text, rank_style = rank
  if rank_text:
    spec = _plain_spec(columns.rank_width or float(zone.w), single_line=True)

    def make_rank(color: str, enable: str | None, alpha: tuple[str, ...], opacity: float) -> TextOverlay:
      png, framed, height = framed_title(namer, rank_text, rank_style, canvas, spec, component.rank_align, color=color)
      framed, x = even_x(framed, 0.0)
      framed, k = even_offset_y(framed, height / 2)
      return TextOverlay(png=replace(png, title=framed), x=str(x), y=f"({center})-{k}",
                         enable=enable, alpha_filters=window_alpha + alpha, opacity=opacity)

    if component.highlight_active:
      overlays += _highlighted(make_rank, rank_style.color, component.inactive_color, rank_style.opacity,
                               timing, total, (), always_visible=True)
    else:
      overlays.append(make_rank(rank_style.color, None, (), rank_style.opacity))

  title_width = max(1.0, zone.w - columns.title_start)
  has_subtitle = bool(subtitle[0].strip())
  for position, (text, style) in enumerate((title, subtitle)):
    if not text.strip():
      continue
    spec = _plain_spec(title_width, ellipsis=component.title_overflow == "ellipsis")

    def placement(framed: TitleSpec, height: float, above: bool = position == 0) -> tuple[TitleSpec, str, str]:
      if not has_subtitle:
        shift = height / 2
      else:
        shift = height + gap / 2 if above else -gap / 2
      framed, x = even_x(framed, columns.title_start)
      framed, k = even_offset_y(framed, shift)
      return framed, str(x), f"({center})-({k})"

    overlays += _metric_title(component, text, style, canvas, spec, placement, timing, total, namer, window_alpha)
  return overlays


def _metric_title(component: RankedList, text: str, style: TextStyle, canvas: Canvas, spec: TitleSpec, placement,
                  timing: ItemTiming, total: float, namer: PngNamer,
                  window_alpha: tuple[str, ...]) -> list[TextOverlay]:
  start, kind, duration, appear_alpha = _title_appearance(component, timing)

  def make(color: str, enable: str | None, alpha: tuple[str, ...], opacity: float) -> TextOverlay:
    png, framed, height = framed_title(namer, text, style, canvas, spec, component.title_align, color=color)
    framed, x, y = placement(framed, height)
    png = replace(png, title=framed)
    if kind == "slide-left":
      x = slide_expr(x, start, duration, height_px(SLIDE_DISTANCE_RATIO, canvas), sign=-1)
    return TextOverlay(png=png, x=x, y=y, enable=enable, alpha_filters=window_alpha + alpha, opacity=opacity)

  if not component.highlight_active:
    return [make(style.color, f"gte(t,{start:.4f})", appear_alpha, style.opacity)]
  return _highlighted(make, style.color, component.inactive_color, style.opacity, timing, total,
                      appear_alpha, always_visible=False)


def _title_appearance(component: RankedList, timing: ItemTiming) -> tuple[float, str, float, tuple[str, ...]]:
  """(start, animation kind, duration, fade filters) of a title's first appearance."""
  animation = component.title_animation
  kind = animation.type if animation.type in _SUPPORTED_TITLE_ANIMATIONS else "fade"
  start = timing.active_start
  duration = animation_seconds(animation.model_copy(update={"type": kind}))
  return start, kind, duration, (fade_in_filter(start, duration),) if kind != "none" else ()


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
  start, kind, duration, appear_alpha = _title_appearance(component, timing)
  x_expr = slide_expr(x, start, duration, height_px(SLIDE_DISTANCE_RATIO, canvas), sign=-1) if kind == "slide-left" else x

  def make(color: str, enable: str | None, alpha: tuple[str, ...], opacity: float) -> TextOverlay:
    png = png_spec(namer, text, style, canvas, width, component.title_align, color=color)
    return TextOverlay(png=png, x=x_expr, y=y, enable=enable, alpha_filters=window_alpha + alpha, opacity=opacity)

  if not component.highlight_active:
    return [make(style.color, f"gte(t,{start:.4f})", appear_alpha, style.opacity)]
  return _highlighted(make, style.color, component.inactive_color, style.opacity, timing, total,
                      appear_alpha, always_visible=False)
