"""Titles laid out like the browser preview: the model of a `decoration` (and of the ranked list
as soon as one of its new options is used). The historical model stays in services/text_render.py.

- line n occupies [top + n·L, top + (n+1)·L], L = line_height × em;
- every word, group and emoji of a line sits on the SAME baseline, at
  line_top + (L − (A + D)) / 2 + A, A and D being the font's ascent and descent;
- the side margins of the backgrounds count in the line width (wrapping and centring);
- what overflows (shadow, backgrounds, outline, descenders) never clips nor moves the text: the image
  is larger than the block and `origin` says where the block starts inside it.

`layout_title` is pure (font metrics only): the planner uses it to place layers, the renderer to draw
them. Everything is measured and drawn at SUPERSAMPLE times the size, then reduced: advances close
to a browser's (unhinted) and fractional strokes. Coordinates are canvas pixels, floats."""
import math
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

from ..services import text_render
from .graphemes import ELLIPSIS, clusters, is_emoji

SUPERSAMPLE = 4

# Decorations, in em (fractions of the font size).
HIGHLIGHT_PAD_X = 0.25
HIGHLIGHT_RADIUS = 0.22
BOX_PAD_X = 0.3
BOX_PAD_Y = 0.05
BOX_RADIUS = 0.12
OUTLINE_WIDTH = 0.03                # visible outside the glyph
OUTLINE_COLOR = "0x0C0C0E"
SHADOW_OFFSET_Y = 0.06
SHADOW_SIGMA = 0.15                 # CSS `text-shadow` blur radius 0.3em
SHADOW_OPACITY = 0.75
SHADOW_COLOR = "0x000000"
# Apple Color Emoji in a browser hangs under the baseline; Pillow puts the whole bitmap above it.
# Measured in Chrome on macOS (32 to 160 px): the same bitmap, this much lower.
EMOJI_BASELINE_DROP = 0.125
# Free room around the block, in em: shadow (0.06 + 3σ), padding, outline, accents, descenders.
BLEED = 0.75


@dataclass(frozen=True)
class TitleSpec:
  """Everything needed to lay out and draw one block of text (immutable, part of the render plan)."""
  kind: str                          # plain | highlight | box | outline | shadow
  highlighted: tuple[int, ...]       # word indices in text.split()
  accent: str
  accent_text: str
  line_height: float | None          # × em ; None = the font's own (A + D)
  band_width: float                  # px: wrapping width, and the width lines are aligned in
  ellipsis: bool = False             # one single line, cut with "…"
  single_line: bool = False          # never wrapped nor cut
  # Position of the band's left edge and of the block's top inside the image.
  origin_x: float = 0.0
  origin_y: float = 0.0
  image_width: int = 0
  image_height: int = 0


@dataclass(frozen=True)
class Word:
  text: str
  index: int


@dataclass(frozen=True)
class PlacedWord:
  word: Word
  x: float                           # from the left edge of the line
  width: float


@dataclass(frozen=True)
class Group:
  """Adjacent highlighted words of ONE line: one single background."""
  x: float
  width: float                       # padding included


@dataclass(frozen=True)
class Line:
  words: tuple[PlacedWord, ...]
  groups: tuple[Group, ...]
  width: float                       # side padding of the backgrounds included


@dataclass(frozen=True)
class Layout:
  lines: tuple[Line, ...]
  line_height: float                 # L, px
  ascent: float
  descent: float
  line_x: tuple[float, ...]          # left edge of each line, from the band's left edge

  @property
  def height(self) -> float:
    return len(self.lines) * self.line_height

  @property
  def width(self) -> float:
    return max((line.width for line in self.lines), default=0.0)

  def baseline(self, index: int) -> float:
    """From the top of the block."""
    return index * self.line_height + (self.line_height - (self.ascent + self.descent)) / 2 + self.ascent


# ── Fonts and measures ──────────────────────────────────────────────────────

@lru_cache(maxsize=64)
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
  # raqm shapes composed emoji (ZWJ, flags) and applies the font's kerning, like a browser.
  engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
  return ImageFont.truetype(path, size, layout_engine=engine)


@lru_cache(maxsize=16)
def _emoji_font(size: int) -> ImageFont.FreeTypeFont:
  engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
  return ImageFont.truetype(text_render.EMOJI_FONT_PATH, size, layout_engine=engine)


def emoji_strike(em: int) -> int:
  """Apple Color Emoji only has bitmap sizes: the next one up (reduced when drawn), or the largest."""
  return next((size for size in text_render._EMOJI_SIZES if size >= em), text_render._EMOJI_SIZES[-1])


def _runs(word: str) -> list[tuple[str, bool]]:
  """(substring, emoji?): text clusters are merged (kerning), each emoji is drawn on its own."""
  runs: list[tuple[str, bool]] = []
  for cluster in clusters(word):
    emoji = text_render._EMOJI_AVAIL and is_emoji(cluster)
    if runs and not emoji and not runs[-1][1]:
      runs[-1] = (runs[-1][0] + cluster, False)
    else:
      runs.append((cluster, emoji))
  return runs


def _run_width(run: str, emoji: bool, font_path: str, em: int) -> float:
  if emoji:
    strike = emoji_strike(em)
    return _emoji_font(strike).getlength(run) * em / strike
  return _font(font_path, em * SUPERSAMPLE).getlength(run) / SUPERSAMPLE


def text_width(text: str, font_path: str, em: int) -> float:
  return sum(_run_width(run, emoji, font_path, em) for run, emoji in _runs(text))


def font_metrics(font_path: str, em: int) -> tuple[float, float]:
  ascent, descent = _font(font_path, em * SUPERSAMPLE).getmetrics()
  return ascent / SUPERSAMPLE, descent / SUPERSAMPLE


# ── Layout ──────────────────────────────────────────────────────────────────

def _place_line(words: list[Word], spec: TitleSpec, font_path: str, em: int) -> Line:
  space = text_width(" ", font_path, em)
  marked = set(spec.highlighted) if spec.kind == "highlight" else set()
  pad = HIGHLIGHT_PAD_X * em
  box = BOX_PAD_X * em if spec.kind == "box" else 0.0
  cursor, group_start = box, None
  placed: list[PlacedWord] = []
  groups: list[Group] = []
  for position, word in enumerate(words):
    if position:
      cursor += space
    inside = word.index in marked
    # Neighbours in the TEXT and on the same line share one background.
    if inside and group_start is None:
      group_start = cursor
      cursor += pad
    width = text_width(word.text, font_path, em)
    placed.append(PlacedWord(word, cursor, width))
    cursor += width
    following = words[position + 1] if position + 1 < len(words) else None
    if inside and (following is None or following.index not in marked or following.index != word.index + 1):
      cursor += pad
      groups.append(Group(group_start, cursor - group_start))
      group_start = None
  return Line(tuple(placed), tuple(groups), cursor + box)


def _truncate(words: list[Word], spec: TitleSpec, font_path: str, em: int) -> Line:
  """The longest start of the line that fits once "…" is added; never cuts inside a cluster."""
  full = _place_line(words, spec, font_path, em)
  if full.width <= spec.band_width + 0.01:
    return full
  pieces = [(position, cluster) for position, word in enumerate(words) for cluster in clusters(word.text)]

  def cut(count: int) -> Line:
    kept: dict[int, str] = {}
    for position, cluster in pieces[:count]:
      kept[position] = kept.get(position, "") + cluster
    shortened = [Word(value, words[position].index) for position, value in kept.items()]
    if not shortened:
      shortened = [Word("", words[0].index)]
    shortened[-1] = Word(shortened[-1].text + ELLIPSIS, shortened[-1].index)
    return _place_line(shortened, spec, font_path, em)

  low, high = 0, len(pieces) - 1          # widths grow with the length: binary search
  while low < high:
    middle = (low + high + 1) // 2
    if cut(middle).width <= spec.band_width + 0.01:
      low = middle
    else:
      high = middle - 1
  return cut(low)


def _wrap(words: list[Word], spec: TitleSpec, font_path: str, em: int) -> list[Line]:
  """Greedy, word by word; a word wider than the band stays whole."""
  lines: list[Line] = []
  current: list[Word] = []
  for word in words:
    if current and _place_line([*current, word], spec, font_path, em).width > spec.band_width + 0.01:
      lines.append(_place_line(current, spec, font_path, em))
      current = [word]
    else:
      current.append(word)
  if current:
    lines.append(_place_line(current, spec, font_path, em))
  return lines


def layout_title(text: str, spec: TitleSpec, font_path: str, em: int, align: str) -> Layout:
  # Any white space, line breaks included, is ONE space (indices of `highlighted` = text.split()).
  words = [Word(value, index) for index, value in enumerate(text.split())]
  if not words:
    lines: list[Line] = []
  elif spec.ellipsis:
    lines = [_truncate(words, spec, font_path, em)]
  elif spec.single_line:
    lines = [_place_line(words, spec, font_path, em)]
  else:
    lines = _wrap(words, spec, font_path, em)
  ascent, descent = font_metrics(font_path, em)
  line_height = spec.line_height * em if spec.line_height is not None else ascent + descent
  offsets = []
  for line in lines:
    free = spec.band_width - line.width
    offsets.append(0.0 if align == "left" else free if align == "right" else free / 2)
  return Layout(tuple(lines), line_height, ascent, descent, tuple(offsets))


def image_frame(layout: Layout, spec: TitleSpec, em: int, stroke_px: float) -> tuple[float, float, int, int]:
  """(margin left of the band, margin above the block, width, height) of an image holding it all."""
  bleed = math.ceil(BLEED * em + stroke_px)
  left = min([0.0, *layout.line_x])
  right = max([spec.band_width, *(x + line.width for x, line in zip(layout.line_x, layout.lines))])
  margin_left = bleed - left
  width = math.ceil(margin_left + right + bleed)
  height = math.ceil(layout.height + 2 * bleed)
  return margin_left, float(bleed), width, height


# ── Drawing ─────────────────────────────────────────────────────────────────

def _rgb(color: str) -> tuple[int, int, int]:
  return text_render._parse_color(color)[:3]


def _paint(layer: Image.Image, mask: Image.Image, color: str) -> None:
  """Composites a solid colour through a mask: anti-aliased edges keep the exact colour."""
  solid = Image.new("RGBA", layer.size, (*_rgb(color), 0))
  solid.putalpha(mask)
  layer.alpha_composite(solid)


def _text_mask(size: tuple[int, int], pieces: list[tuple[float, float, str]], font: ImageFont.FreeTypeFont,
               stroke: int = 0) -> Image.Image:
  """pieces: (x, baseline, text) in supersampled pixels."""
  mask = Image.new("L", size, 0)
  draw = ImageDraw.Draw(mask)
  for x, y, value in pieces:
    draw.text((x, y), value, font=font, fill=255, anchor="ls", stroke_width=stroke, stroke_fill=255)
  return mask


def _line_pieces(layout: Layout, index: int, spec: TitleSpec, font_path: str, em: int):
  """(word, run, emoji?, x, baseline) in image pixels, for one line."""
  baseline = spec.origin_y + layout.baseline(index)
  for placed in layout.lines[index].words:
    x = spec.origin_x + layout.line_x[index] + placed.x
    for run, emoji in _runs(placed.word.text):
      yield placed.word, run, emoji, x, baseline
      x += _run_width(run, emoji, font_path, em)


def _emoji_image(run: str, em: int) -> tuple[Image.Image, int, float]:
  """(emoji at the requested size, x offset, offset from the TEXT baseline to its top, unrounded:
  the caller rounds the final position once)."""
  strike = emoji_strike(em)
  font = _emoji_font(strike)
  left, top, right, bottom = font.getbbox(run, anchor="ls")
  image = Image.new("RGBA", (max(1, int(right - left)), max(1, int(bottom - top))), (0, 0, 0, 0))
  ImageDraw.Draw(image).text((-left, -top), run, font=font, anchor="ls", embedded_color=True)
  scale = em / strike
  resized = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)
  return resized, round(left * scale), top * scale + EMOJI_BASELINE_DROP * em


def _shadow(layout: Layout, spec: TitleSpec, font_path: str, em: int) -> Image.Image:
  """One shadow for the whole text, under all of it (emoji silhouettes included)."""
  size = (spec.image_width * SUPERSAMPLE, spec.image_height * SUPERSAMPLE)
  pieces = []
  emojis = []
  for index in range(len(layout.lines)):
    for _, run, emoji, x, baseline in _line_pieces(layout, index, spec, font_path, em):
      if emoji:
        emojis.append((run, x, baseline))
      else:
        pieces.append((x * SUPERSAMPLE, baseline * SUPERSAMPLE, run))
  mask = _text_mask(size, pieces, _font(font_path, em * SUPERSAMPLE)).resize(
    (spec.image_width, spec.image_height), Image.BOX,
  )
  for run, x, baseline in emojis:
    glyph, dx, dy = _emoji_image(run, em)
    alpha = glyph.getchannel("A")
    mask.paste(255, (round(x) + dx, round(baseline + dy)), alpha)
  offset = Image.new("L", mask.size, 0)
  offset.paste(mask, (0, round(SHADOW_OFFSET_Y * em)))
  blurred = offset.filter(ImageFilter.GaussianBlur(SHADOW_SIGMA * em))
  layer = Image.new("RGBA", mask.size, (0, 0, 0, 0))
  _paint(layer, blurred.point(lambda value: round(value * SHADOW_OPACITY)), SHADOW_COLOR)
  return layer


def _draw_line(layout: Layout, index: int, spec: TitleSpec, font_path: str, em: int, color: str,
               stroke_px: float, stroke_color: str) -> tuple[Image.Image, list]:
  """(backgrounds + text of one line, its emojis to composite on top)."""
  size = (spec.image_width * SUPERSAMPLE, spec.image_height * SUPERSAMPLE)
  layer = Image.new("RGBA", size, (0, 0, 0, 0))
  line = layout.lines[index]
  line_left = spec.origin_x + layout.line_x[index]
  baseline = spec.origin_y + layout.baseline(index)

  # Backgrounds cover the font's area (baseline − A to baseline + D), not the line height.
  backgrounds = []
  if spec.kind == "highlight":
    backgrounds = [(line_left + g.x, g.width, 0.0, HIGHLIGHT_RADIUS * em) for g in line.groups]
  elif spec.kind == "box":
    backgrounds = [(line_left, line.width, BOX_PAD_Y * em, BOX_RADIUS * em)]
  if backgrounds:
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for x, width, pad_y, radius in backgrounds:
      draw.rounded_rectangle([
        x * SUPERSAMPLE, (baseline - layout.ascent - pad_y) * SUPERSAMPLE,
        (x + width) * SUPERSAMPLE - 1, (baseline + layout.descent + pad_y) * SUPERSAMPLE - 1,
      ], radius=radius * SUPERSAMPLE, fill=255)
    _paint(layer, mask, spec.accent)

  by_color: dict[str, list] = {}
  every, emojis = [], []
  for word, run, emoji, x, y in _line_pieces(layout, index, spec, font_path, em):
    if emoji:
      emojis.append((run, x, y))
      continue
    marked = word.index in spec.highlighted
    if spec.kind == "box":
      fill = spec.accent_text
    elif spec.kind == "highlight":
      fill = spec.accent_text if marked else color
    elif spec.kind in ("outline", "shadow"):
      fill = spec.accent if marked else color
    else:
      fill = color
    piece = (x * SUPERSAMPLE, y * SUPERSAMPLE, run)
    by_color.setdefault(fill, []).append(piece)
    every.append(piece)

  font = _font(font_path, em * SUPERSAMPLE)
  if stroke_px > 0 and every:          # under the fill: only its outer part shows
    _paint(layer, _text_mask(size, every, font, stroke=max(1, round(stroke_px * SUPERSAMPLE))), stroke_color)
  for fill, pieces in by_color.items():
    _paint(layer, _text_mask(size, pieces, font), fill)
  return layer.resize((spec.image_width, spec.image_height), Image.BOX), emojis


def stroke_of(kind: str, em: int, border_px: float, border_color: str) -> tuple[float, str]:
  """A decoration owns its outline; only an undecorated ranked-list text keeps `style.border`."""
  if kind == "outline":
    return OUTLINE_WIDTH * em, OUTLINE_COLOR
  return float(border_px), border_color


def render_title_png(text: str, spec: TitleSpec, font_path: str, em: int, color: str, align: str,
                     stroke_px: float, stroke_color: str, output_path: str) -> tuple[int, int]:
  layout = layout_title(text, spec, font_path, em, align)
  canvas = Image.new("RGBA", (spec.image_width, spec.image_height), (0, 0, 0, 0))
  if spec.kind == "shadow":
    canvas.alpha_composite(_shadow(layout, spec, font_path, em))
  # Line by line from the top: a line's backgrounds, then its text.
  for index in range(len(layout.lines)):
    layer, emojis = _draw_line(layout, index, spec, font_path, em, color, stroke_px, stroke_color)
    canvas.alpha_composite(layer)
    for run, x, baseline in emojis:
      glyph, dx, dy = _emoji_image(run, em)
      canvas.alpha_composite(glyph, (max(0, round(x) + dx), max(0, round(baseline + dy))))
  canvas.save(output_path, "PNG")
  return canvas.size
