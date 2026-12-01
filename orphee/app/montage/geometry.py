"""Pure normalised-to-pixel conversions and crop computations.

One rule, shared with the front's preview (see the docs):
px_x = round(x * canvas_width), px_y = round(y * canvas_height)
text and border sizes in px = round(value * canvas_height)."""
from dataclasses import dataclass

from .constants import FREE_SHAPE, SHAPE_RATIOS
from .scene import Canvas, Rect


@dataclass(frozen=True)
class PixelRect:
  x: int
  y: int
  w: int
  h: int


def _even(value: float) -> int:
  """libx264 with yuv420p needs even dimensions."""
  return max(2, int(round(value / 2)) * 2)


def rect_px(rect: Rect, canvas: Canvas, even: bool = False) -> PixelRect:
  x = int(round(rect.x * canvas.width))
  y = int(round(rect.y * canvas.height))
  w = rect.w * canvas.width
  h = rect.h * canvas.height
  if even:
    return PixelRect(x, y, _even(w), _even(h))
  return PixelRect(x, y, int(round(w)), int(round(h)))


def x_px(value: float, canvas: Canvas) -> int:
  return int(round(value * canvas.width))


def y_px(value: float, canvas: Canvas) -> int:
  return int(round(value * canvas.height))


def height_px(value: float, canvas: Canvas) -> int:
  """Size relative to the canvas height (texts, borders)."""
  return int(round(value * canvas.height))


def _ratio(shape_or_ratio) -> float:
  return SHAPE_RATIOS[shape_or_ratio] if isinstance(shape_or_ratio, str) else shape_or_ratio


def slot_ratio(shape: str, dest: Rect, canvas: Canvas) -> float:
  """Width/height ratio a layer must have: its shape's, or its zone's own (free shape)."""
  if shape == FREE_SHAPE:
    return (dest.w * canvas.width) / (dest.h * canvas.height)
  return SHAPE_RATIOS[shape]


def _snap(value: float) -> int:
  """Nearest even pixel."""
  return int(round(value / 2)) * 2


def slot_rects_px(dests: list[Rect], canvas: Canvas, free: bool) -> list[PixelRect]:
  """Pixel zones of a clip's layers (even sizes).

  With a free shape, the EDGES are snapped to the even grid (also where ffmpeg's yuv420p overlay
  puts a layer), so that two zones sharing an edge keep sharing it: no background line between two
  screens. Clips with fixed shapes only keep the historical rounding."""
  if not free:
    return [rect_px(d, canvas, even=True) for d in dests]
  rects = []
  for dest in dests:
    left, top = _snap(dest.x * canvas.width), _snap(dest.y * canvas.height)
    right, bottom = _snap((dest.x + dest.w) * canvas.width), _snap((dest.y + dest.h) * canvas.height)
    rects.append(PixelRect(left, top, max(2, right - left), max(2, bottom - top)))
  return rects


def fit_crop_to_shape(crop: Rect, shape: "str | float", source_aspect: float) -> Rect:
  """Fixes a crop whose ratio (on the REAL source) does not match its shape: keeps the centre and
  height and adjusts the width (or the reverse if it would overflow), never leaving the source."""
  expected = _ratio(shape)
  center_x, center_y = crop.x + crop.w / 2, crop.y + crop.h / 2
  h = crop.h
  w = h * expected / source_aspect
  if w > 1.0:
    w = 1.0
    h = w * source_aspect / expected
  x = min(max(center_x - w / 2, 0.0), 1.0 - w)
  y = min(max(center_y - h / 2, 0.0), 1.0 - h)
  return Rect(x=x, y=y, w=w, h=h)


def crop_aspect(crop: Rect, source_aspect: float) -> float:
  return (crop.w * source_aspect) / crop.h


def cover_scale(crop: Rect, source_w: int, source_h: int, dest: PixelRect) -> float:
  """Upscaling applied to the crop to cover `dest`."""
  crop_w, crop_h = crop.w * source_w, crop.h * source_h
  return max(dest.w / crop_w, dest.h / crop_h)


def apply_side_margins(dest: PixelRect, canvas_width: int, left: int, right: int,
                       shape: "str | float") -> PixelRect:
  """Apply the video's side margins (px): the layer stays at least `left` px from the left edge and
  `right` px from the right one.

  If it has to shrink, its height follows (the shape's ratio is kept) and it stays centred in its
  original zone; a layer that already clears the margins is returned unchanged, never enlarged."""
  new_left = max(dest.x, left)
  new_right = min(dest.x + dest.w, canvas_width - right)
  new_w = _even(max(new_right - new_left, 2))
  if new_w >= dest.w:
    return dest
  new_h = _even(new_w / _ratio(shape))
  return PixelRect(new_left, dest.y + (dest.h - new_h) // 2, new_w, new_h)
