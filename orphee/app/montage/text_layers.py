"""Resolved text -> ffmpeg overlays (animations, typewriter, display window): one PNG per text,
`overlay` with `enable`, opacity through `fade ... alpha=1`, sliding through a position expression
depending on `t`."""
from dataclasses import dataclass

import math
from dataclasses import replace
from typing import Optional

from ..services import text_render
from .constants import DEFAULT_ANIMATION_SECONDS, SLIDE_DISTANCE_RATIO
from .fonts import font_path
from .geometry import height_px, x_px, y_px
from .graphemes import clusters
from .plan import PngSpec, TextOverlay
from .scene import Animation, Canvas, TextDecoration, TextDest, TextElement, TextStyle
from .title_render import TitleSpec, image_frame, layout_title, stroke_of


class PngNamer:
  """Unique and deterministic PNG names for a render plan."""

  def __init__(self) -> None:
    self._count = 0

  def next_name(self) -> str:
    self._count += 1
    return f"text_{self._count}.png"


@dataclass(frozen=True)
class TextPlacement:
  """A text ready to draw: variables resolved, window in absolute time."""
  text: str
  dest: TextDest
  style: TextStyle
  animation: Animation
  start: float
  end: float
  decoration: Optional[TextDecoration] = None
  overflow: str = "wrap"
  top: Optional[float] = None      # canvas px, replaces dest.y (text placed `below` another)


def title_spec(decoration: Optional[TextDecoration], band_width: float, ellipsis: bool) -> TitleSpec:
  deco = decoration or TextDecoration()
  return TitleSpec(
    kind=deco.type, highlighted=tuple(sorted(set(deco.words))), accent=deco.accent, accent_text=deco.accent_text,
    line_height=deco.line_height, band_width=band_width, ellipsis=ellipsis,
  )


def _ellipsized(text: str, style: TextStyle, canvas: Canvas, width_px: int) -> str:
  """Historical drawing, one line: line breaks become spaces."""
  return text_render.ellipsize(
    clusters(" ".join(text.split())), font_path(style.font), max(1, height_px(style.size, canvas)),
    height_px(style.border, canvas), width_px,
  )


def block_height(element: TextElement, resolved: str, canvas: Canvas) -> float:
  """Height (px) of a text block as rendered: its lines × their height."""
  if not resolved.strip():
    return 0.0
  style = element.style
  em = max(1, height_px(style.size, canvas))
  if element.decoration is not None:
    spec = title_spec(element.decoration, element.dest.w * canvas.width, element.overflow == "ellipsis")
    return layout_title(resolved, spec, font_path(style.font), em, element.dest.align).height
  band_w = x_px(element.dest.w, canvas)
  if element.overflow == "ellipsis":
    resolved = _ellipsized(resolved, style, canvas, band_w)
  return float(text_render.block_height_px(
    resolved, font_path(style.font), em, height_px(style.border, canvas), band_w,
  ))


def framed_title(namer: PngNamer, text: str, style: TextStyle, canvas: Canvas, spec: TitleSpec, align: str,
                 color: Optional[str] = None, border: bool = True) -> tuple[PngSpec, TitleSpec, float]:
  """PNG of a browser-layout block: (spec, framed title with its margins not yet aligned, block height)."""
  em = max(1, height_px(style.size, canvas))
  border_px = height_px(style.border, canvas) if border else 0
  layout = layout_title(text, spec, font_path(style.font), em, align)
  stroke_px, _ = stroke_of(spec.kind, em, border_px, style.border_color)
  margin_x, margin_y, width, height = image_frame(layout, spec, em, stroke_px)
  framed = replace(spec, origin_x=margin_x, origin_y=margin_y, image_width=width, image_height=height)
  png = PngSpec(
    filename=namer.next_name(), text=text, font_key=style.font, size_px=em, color=color or style.color,
    border_px=border_px, border_color=style.border_color, max_width_px=int(round(spec.band_width)),
    align=align, title=framed,
  )
  return png, framed, layout.height


def even_x(framed: TitleSpec, band_left: float) -> tuple[TitleSpec, int]:
  """(spec, overlay x) putting the band at exactly `band_left`: ffmpeg's yuv420p overlay truncates
  positions to even pixels, so the fraction is moved INSIDE the image."""
  x = int((band_left - framed.origin_x) // 2) * 2
  shift = band_left - x
  return replace(framed, origin_x=shift, image_width=framed.image_width + int(shift - framed.origin_x) + 2), x


def even_offset_y(framed: TitleSpec, below_top: float) -> tuple[TitleSpec, int]:
  """(spec, k) for an image placed at `axis − k`, the block's top being `below_top` px under the
  axis' offset. k is an EVEN integer: two images on the same (possibly moving) axis are truncated
  alike by the overlay, so they never drift apart."""
  k = math.ceil((framed.origin_y + below_top) / 2) * 2
  origin_y = k - below_top
  return replace(framed, origin_y=origin_y, image_height=framed.image_height + int(origin_y - framed.origin_y) + 2), k


def _decorated(namer: PngNamer, text: str, placement: TextPlacement, canvas: Canvas) -> tuple[PngSpec, str, str]:
  """(png, x, y): the image starts on an even pixel (yuv420p overlay would round it) and the block
  sits inside it at its exact, possibly fractional, position."""
  dest = placement.dest
  band_left = dest.x * canvas.width
  top = placement.top if placement.top is not None else dest.y * canvas.height
  spec = title_spec(placement.decoration, dest.w * canvas.width, placement.overflow == "ellipsis")
  png, framed, _ = framed_title(namer, text, placement.style, canvas, spec, dest.align, border=False)
  framed, x = even_x(framed, band_left)
  y = int((top - framed.origin_y) // 2) * 2
  shift_y = top - y
  framed = replace(framed, origin_y=shift_y, image_height=framed.image_height + int(shift_y - framed.origin_y) + 2)
  return replace(png, title=framed), str(x), str(y)


def enable_between(start: float, end: float) -> str:
  return f"between(t,{start:.4f},{end:.4f})"


def fade_in_filter(start: float, duration: float) -> str:
  return f"fade=t=in:st={start:.4f}:d={duration:.4f}:alpha=1"


def fade_out_filter(start: float, duration: float) -> str:
  return f"fade=t=out:st={start:.4f}:d={duration:.4f}:alpha=1"


def animation_seconds(animation: Animation) -> float:
  return animation.duration if animation.duration is not None else DEFAULT_ANIMATION_SECONDS[animation.type]


def aligned_x(band_x: int, band_w: int, align: str) -> str:
  """x expression aligning the image (width overlay_w) in the band."""
  if align == "left":
    return str(band_x)
  if align == "right":
    return f"{band_x}+{band_w}-overlay_w"
  return f"{band_x}+({band_w}-overlay_w)/2"


def slide_expr(base: str, start: float, duration: float, distance: int, sign: int) -> str:
  """Position reaching `base` in `duration` seconds from `distance` px away (sign=-1: from the left or
  top, +1: from the right or bottom)."""
  op = "+" if sign > 0 else "-"
  return f"if(lt(t-{start:.4f},{duration:.4f}),{base}{op}({duration:.4f}-(t-{start:.4f}))/{duration:.4f}*{distance},{base})"


def png_spec(namer: PngNamer, text: str, style: TextStyle, canvas: Canvas, max_width_px: int,
             align: str, color: str | None = None) -> PngSpec:
  return PngSpec(
    filename=namer.next_name(), text=text, font_key=style.font,
    size_px=max(1, height_px(style.size, canvas)), color=color or style.color,
    border_px=height_px(style.border, canvas), border_color=style.border_color,
    max_width_px=max_width_px, align=align,
  )


def text_overlays(placement: TextPlacement, canvas: Canvas, namer: PngNamer) -> list[TextOverlay]:
  """Overlays of a text according to its animation. A typewriter whose resolved text is too long must
  have been turned into `fade` beforehand."""
  if placement.end <= placement.start or not placement.text.strip():
    return []
  kind = placement.animation.type
  duration = min(animation_seconds(placement.animation), placement.end - placement.start)

  if kind == "typewriter":
    return _typewriter(placement, canvas, namer, duration)

  png, base_x, base_y = _static_layer(placement.text, placement, canvas, namer)
  enable = enable_between(placement.start, placement.end)
  x, y, alpha = base_x, base_y, ()
  distance = height_px(SLIDE_DISTANCE_RATIO, canvas)
  if kind == "fade":
    alpha = (fade_in_filter(placement.start, duration),)
  elif kind == "slide-left":
    alpha = (fade_in_filter(placement.start, duration),)
    x = slide_expr(base_x, placement.start, duration, distance, sign=-1)
  elif kind == "slide-bottom":
    alpha = (fade_in_filter(placement.start, duration),)
    y = slide_expr(base_y, placement.start, duration, distance, sign=+1)
  return [TextOverlay(png=png, x=x, y=y, enable=enable, alpha_filters=alpha, opacity=placement.style.opacity)]


def _static_layer(text: str, placement: TextPlacement, canvas: Canvas, namer: PngNamer) -> tuple[PngSpec, str, str]:
  """(png, x, y) of a text at rest, in either drawing model."""
  if placement.decoration is not None:
    return _decorated(namer, text, placement, canvas)
  dest = placement.dest
  band_x, band_w = x_px(dest.x, canvas), x_px(dest.w, canvas)
  top = int(round(placement.top)) if placement.top is not None else y_px(dest.y, canvas)
  if placement.overflow == "ellipsis":
    text = _ellipsized(text, placement.style, canvas, band_w)
  png = png_spec(namer, text, placement.style, canvas, band_w, dest.align)
  return png, aligned_x(band_x, band_w, dest.align), str(top)


def _typewriter(placement: TextPlacement, canvas: Canvas, namer: PngNamer, duration: float) -> list[TextOverlay]:
  """One image per prefix, each shown for duration/N seconds; the full text stays until the end."""
  text = placement.text
  count = len(text)
  step = duration / count
  overlays = []
  for index in range(count):
    on = placement.start + index * step
    off = placement.end if index == count - 1 else placement.start + (index + 1) * step
    png, x, y = _static_layer(text[: index + 1], placement, canvas, namer)
    overlays.append(TextOverlay(png=png, x=x, y=y, enable=enable_between(on, off), opacity=placement.style.opacity))
  return overlays
