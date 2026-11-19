"""Conversions pures normalisé -> pixels, et calculs de recadrage.

Règle unique, partagée avec l'aperçu du front (voir la doc) :
  px_x = round(x * largeur_canevas), px_y = round(y * hauteur_canevas)
  taille de texte / bordure en px = round(valeur * hauteur_canevas)."""
from dataclasses import dataclass

from .constants import SHAPE_RATIOS
from .scene import Canvas, Rect


@dataclass(frozen=True)
class PixelRect:
  x: int
  y: int
  w: int
  h: int


def _even(value: float) -> int:
  """libx264/yuv420p exige des dimensions paires."""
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
  """Taille relative à la hauteur du canevas (textes, bordures)."""
  return int(round(value * canvas.height))


def fit_crop_to_shape(crop: Rect, shape: str, source_aspect: float) -> Rect:
  """Corrige un crop dont le ratio (sur la VRAIE source) ne correspond pas à
  sa forme : garde le centre et la hauteur, ajuste la largeur (ou l'inverse
  si la largeur déborderait), sans jamais sortir de la source."""
  expected = SHAPE_RATIOS[shape]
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
  """Facteur d'agrandissement appliqué au crop pour couvrir `dest`."""
  crop_w, crop_h = crop.w * source_w, crop.h * source_h
  return max(dest.w / crop_w, dest.h / crop_h)
