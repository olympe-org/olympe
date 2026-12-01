"""Measures subtitle text to place pills (pure function).

A pill behind ONE word needs its position, which libass does not give. It is computed with the same
font files as libass, with Pillow, at the right size:

- libass reads `Fontsize` as the cell height (winAscent + winDescent of the OS/2 table), not the em
  size Pillow expects: em = Fontsize × unitsPerEm / (winAscent + winDescent). Widths then match
  libass within about 1 %.
- Widths are advances (getlength) measured at 16x and scaled back, to keep precision at small sizes.
- Vertically, libass centres the cell (height = Fontsize) on the `\\an5` anchor; the baseline is
  winAscent below the top of the cell. A pill spans ascender to descender (hhea table) around the
  baseline, the visual extent of a line.

Known limits: no GPOS kerning (a few pixels per line, absorbed by the pill padding) and no emoji."""
import struct
from dataclasses import dataclass
from functools import lru_cache

from PIL import ImageFont

from .fonts import font_path

_SUPERSAMPLE = 16


@dataclass(frozen=True)
class FontMetrics:
  units_per_em: int
  win_ascent: int
  win_descent: int
  hhea_ascent: int
  hhea_descent: int  # positive


@lru_cache(maxsize=None)
def font_metrics(key: str) -> FontMetrics:
  """Read from the sfnt tables of the file (head, hhea, OS/2)."""
  with open(font_path(key), "rb") as f:
    data = f.read()
  tables = {}
  for index in range(struct.unpack(">H", data[4:6])[0]):
    tag, _, offset, _ = struct.unpack(">4sIII", data[12 + 16 * index: 28 + 16 * index])
    tables[tag.decode("latin-1")] = offset
  units = struct.unpack(">H", data[tables["head"] + 18: tables["head"] + 20])[0]
  hhea_ascent, hhea_descent = struct.unpack(">hh", data[tables["hhea"] + 4: tables["hhea"] + 8])
  win_ascent, win_descent = hhea_ascent, -hhea_descent
  if "OS/2" in tables:
    win_ascent, win_descent = struct.unpack(">HH", data[tables["OS/2"] + 74: tables["OS/2"] + 78])
    if win_ascent + win_descent == 0:
      win_ascent, win_descent = hhea_ascent, -hhea_descent
  return FontMetrics(units, win_ascent, win_descent, hhea_ascent, -hhea_descent)


def em_px(key: str, fontsize_px: float) -> float:
  """Real em size (px) of a given ASS `Fontsize`."""
  metrics = font_metrics(key)
  return fontsize_px * metrics.units_per_em / (metrics.win_ascent + metrics.win_descent)


@lru_cache(maxsize=256)
def _pil_font(path: str, size: int) -> ImageFont.FreeTypeFont:
  return ImageFont.truetype(path, size)


def text_width(key: str, fontsize_px: float, text: str) -> float:
  """Advance width of `text` in px, spaces included."""
  if not text:
    return 0.0
  font = _pil_font(font_path(key), max(1, round(em_px(key, fontsize_px) * _SUPERSAMPLE)))
  return font.getlength(text) / _SUPERSAMPLE


@dataclass(frozen=True)
class WordBox:
  """Horizontal extent of a word in its line centred on x = 0."""
  left: float
  width: float


def reserved_gap(key: str, fontsize_px: float, words: list[str], scale: float) -> float:
  """Extra space (px) added to each space of a line so that a word enlarged by `scale` around its
  centre still leaves a normal space to its neighbours: it overflows by (scale − 1) × its width,
  half on each side, so half the overflow of the widest word is reserved."""
  if scale <= 1.0 or not words:
    return 0.0
  return (scale - 1.0) * max(text_width(key, fontsize_px, word) for word in words) / 2


def line_layout(key: str, fontsize_px: float, words: list[str], extra_gap: float = 0.0) -> tuple[float, list[WordBox]]:
  """(line width, extent of each word) for a line centred on x = 0. A word's position follows from the
  width of the preceding text plus a space, which is what libass advances before drawing it.
  `extra_gap`: extra px added to EVERY space of the line."""
  total = text_width(key, fontsize_px, " ".join(words)) + extra_gap * max(0, len(words) - 1)
  boxes, left = [], -total / 2
  for index, word in enumerate(words):
    before = text_width(key, fontsize_px, " ".join(words[:index]) + " ") + extra_gap * index if index else 0.0
    boxes.append(WordBox(left + before, text_width(key, fontsize_px, word)))
  return total, boxes


def vertical_extent(key: str, fontsize_px: float, center_y: float) -> tuple[float, float]:
  """(top, bottom) in px of a line anchored with \\an5 at `center_y`."""
  metrics = font_metrics(key)
  scale = em_px(key, fontsize_px) / metrics.units_per_em
  baseline = center_y - fontsize_px / 2 + metrics.win_ascent * scale
  return baseline - metrics.hhea_ascent * scale, baseline + metrics.hhea_descent * scale
