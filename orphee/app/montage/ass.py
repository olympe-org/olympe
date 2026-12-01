"""Builds the ASS subtitle file (libass, `subtitles` filter) from each clip's timed words. Pure function.

- Script resolution = canvas (PlayResX/Y), so a track's area and size convert like everything else.
- Four modes (`track.mode`), each with its built-in animation (`track.animated` False: static):
  · plain:        one sentence (one line) at a time, simple fade;
  · karaoke_fill: \\k tags, a spoken word changes from the normal colour (SecondaryColour) to
                  `highlight_color` and keeps it;
  · active_word:  the whole line, only the current word highlighted (colour or a pill behind it)
                  with a light pop around it; `active_scale` enlarges it;
  · word_reveal:  words appear as they are spoken, in groups of `words_per_group`, each popping
                  from its own centre, with an optional pill behind the newest one.
- ABSOLUTE RULE: an animation never moves the layout. Word positions are computed ONCE
  (subtitle_metrics); only opacity, or the size of the highlighted element around ITS OWN centre,
  is animated (\\an5 + \\pos on the word's centre: libass scales around the anchor). The enlarged
  active word is a separate layer above the line; its original below is made transparent, not
  removed, so the line does not move.
- Pills and line backgrounds are ASS vector drawings (layer 0) behind the text (layer 1 or 2).
  A word's position in its line comes from subtitle_metrics.py (measured with the registry fonts).
- Times are shifted by each clip's position in the timeline (fades included) and bounded to the
  clip's display window."""
from dataclasses import dataclass

from .captions import TimedWord, split_lines
from .fonts import font_family
from .geometry import height_px, rect_px
from .scene import Scene, SubtitleTrack
from .subtitle_metrics import line_layout, reserved_gap, vertical_extent
from .timing import clip_windows, display_windows

# A line stays on screen at most this long after its last word.
LINE_HOLD_SECONDS = 0.3
KARAOKE_STYLE = "Karaoke"
TEXT_STYLE = "Text"
CENTER_ALIGNMENT = 5  # \\an5: anchored at the centre
# Animation durations in ms, never much above 150 ms.
KARAOKE_FADE_MS = 100
PLAIN_FADE_MS = 150
ACTIVE_LINE_FADE_MS = 120
POP_MS = 120
POP_FROM_SCALE = 0.85  # a pop starts at 85 % of the final size
BEZIER_CIRCLE = 0.5523  # control point of a quarter circle as a cubic Bezier

LAYER_LINE_BOX, LAYER_WORD_BOX, LAYER_TEXT, LAYER_ACTIVE_WORD = 0, 1, 2, 3


@dataclass(frozen=True)
class ClipCaptions:
  """Words of a clip in LOCAL time (0 = start of the clip). A translated track has approximate word
  times (captions.approximate_words), which every mode relies on."""
  clip_index: int
  words: tuple[TimedWord, ...]


def ass_color(color: str, opacity: float = 1.0) -> str:
  """0xRRGGBB -> &HAABBGGRR (ASS order; ASS alpha: 00 opaque, FF transparent)."""
  rgb = color[2:].upper()
  alpha = int(round((1.0 - opacity) * 255))
  return f"&H{alpha:02X}{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}"


def _bgr(color: str) -> str:
  """Colour for an inline tag (`\\1c{...}&`): `&HBBGGRR`, without alpha."""
  return "&H" + ass_color(color)[4:]


def ass_time(seconds: float) -> str:
  centis = max(0, int(round(seconds * 100)))
  hours, rest = divmod(centis, 360000)
  minutes, rest = divmod(rest, 6000)
  secs, cs = divmod(rest, 100)
  return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _escape(text: str) -> str:
  return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _style(name: str, track: SubtitleTrack, scene: Scene, primary: str, secondary: str) -> str:
  family, bold = font_family(track.style.font)
  size = height_px(track.style.size, scene.canvas)
  outline = height_px(track.style.border, scene.canvas)
  shadow = track.shadow
  back = ass_color(shadow.color, shadow.opacity) if shadow else "&H00000000"
  shadow_px = height_px(shadow.offset, scene.canvas) if shadow else 0
  return (
    f"Style: {name},{family},{size},{ass_color(primary)},{ass_color(secondary)},{ass_color(track.style.border_color)},"
    f"{back},{-1 if bold else 0},0,0,0,100,100,0,0,1,{outline},{shadow_px},{CENTER_ALIGNMENT},0,0,0,1"
  )


def _header(scene: Scene, track: SubtitleTrack) -> list[str]:
  style = track.style
  return [
    "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {scene.canvas.width}", f"PlayResY: {scene.canvas.height}",
    "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
    "[V4+ Styles]",
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
    "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
    "MarginR, MarginV, Encoding",
    _style(KARAOKE_STYLE, track, scene, track.highlight_color, style.color),
    _style(TEXT_STYLE, track, scene, style.color, style.color),
    "",
    "[Events]",
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
  ]


# ── Track geometry ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Geometry:
  track: SubtitleTrack
  center_x: int
  center_y: int
  fontsize: int      # px, as written in the ASS style
  outline: int       # px
  scene: Scene
  zone_width: int = 0  # px

  def gap(self, shown: list[str]) -> float:
    """Extra width added to every space of the line to make room for the enlarged active word
    (active_word with active_scale > 1), else 0."""
    if self.track.mode != "active_word":
      return 0.0
    return reserved_gap(self.track.style.font, self.fontsize, shown, self.track.active_scale)

  def layout(self, shown: list[str]):
    return line_layout(self.track.style.font, self.fontsize, shown, self.gap(shown))

  def shown(self, word: TimedWord) -> str:
    text = _escape(word.text)
    return text.upper() if self.track.uppercase else text

  def px(self, fraction: float) -> int:
    return height_px(fraction, self.scene.canvas)


def _geometry(scene: Scene, track: SubtitleTrack) -> _Geometry:
  zone = rect_px(track.zone, scene.canvas)
  return _Geometry(
    track, zone.x + zone.w // 2, zone.y + zone.h // 2, height_px(track.style.size, scene.canvas),
    height_px(track.style.border, scene.canvas), scene, zone.w,
  )


# ── Event building blocks ───────────────────────────────────────────────────

def _fade(track: SubtitleTrack, milliseconds: int) -> str:
  return f"\\fad({milliseconds},0)" if track.animated else ""


def _scale_tags(final: float, animated: bool) -> str:
  """Final size `final` (1.0 = normal) around the element's centre. Animated: starts at
  POP_FROM_SCALE × final and reaches it in POP_MS."""
  end = int(round(final * 100))
  if animated:
    start = int(round(final * POP_FROM_SCALE * 100))
    return f"\\fscx{start}\\fscy{start}\\t(0,{POP_MS},\\fscx{end}\\fscy{end})"
  return f"\\fscx{end}\\fscy{end}" if end != 100 else ""


def _rounded_rect(width: int, height: int, radius: int) -> str:
  """Rounded rectangle as ASS drawing commands, top left corner at (0, 0)."""
  radius = max(0, min(radius, width // 2, height // 2))
  if radius == 0:
    return f"m 0 0 l {width} 0 {width} {height} 0 {height}"
  k = int(round(radius * BEZIER_CIRCLE))
  r, w, h = radius, width, height
  return (
    f"m {r} 0 l {w - r} 0 b {w - r + k} 0 {w} {r - k} {w} {r} l {w} {h - r} "
    f"b {w} {h - r + k} {w - r + k} {h} {w - r} {h} l {r} {h} b {r - k} {h} 0 {h - r + k} 0 {h - r} "
    f"l 0 {r} b 0 {r - k} {r - k} 0 {r} 0"
  )


def _dialogue(layer: int, start: float, end: float, style: str, text: str) -> str:
  return f"Dialogue: {layer},{ass_time(start)},{ass_time(end)},{style},,0,0,0,,{text}"


def _box_event(layer: int, start: float, end: float, geometry: _Geometry, center_x: float, left: float, width: float,
               color: str, opacity: float, radius: float, padding: float, tags: str, scale: float = 1.0) -> str:
  """Pill or background covering [left, left+width] (relative to center_x), one text line high plus
  padding and outline. `scale`: the text area is that of an enlarged word, centred on it. `tags`:
  animation, whose origin is the centre of the pill, hence of the word."""
  pad = geometry.px(padding) + geometry.outline
  top, bottom = vertical_extent(geometry.track.style.font, geometry.fontsize, geometry.center_y)
  box_w, box_h = int(round(width * scale + 2 * pad)), int(round((bottom - top) * scale + 2 * pad))
  cx = int(round(center_x + left + width / 2))
  cy = int(round(geometry.center_y + ((top + bottom) / 2 - geometry.center_y) * scale))
  path = _rounded_rect(box_w, box_h, geometry.px(radius))
  head = (
    f"{{\\an{CENTER_ALIGNMENT}\\pos({cx},{cy}){tags}\\p1\\bord0\\shad0\\1c{_bgr(color)}&"
    f"\\1a&H{int(round((1.0 - opacity) * 255)):02X}&}}"
  )
  return _dialogue(layer, start, end, TEXT_STYLE, f"{head}{path}{{\\p0}}")


def _position(geometry: _Geometry, tags: str = "") -> str:
  return f"{{\\an{CENTER_ALIGNMENT}\\pos({geometry.center_x},{geometry.center_y}){tags}}}"


def _line_box_event(start: float, end: float, geometry: _Geometry, extent: tuple[float, float], tags: str) -> list[str]:
  box = geometry.track.line_box
  if box is None:
    return []
  left, width = extent
  return [_box_event(
    LAYER_LINE_BOX, start, end, geometry, geometry.center_x, left, width,
    box.color, box.opacity, box.radius, box.padding, tags,
  )]


def _karaoke_text(line: list[str], times: list[TimedWord], line_end: float) -> str:
  parts = []
  for index, (text, word) in enumerate(zip(line, times)):
    until = times[index + 1].start if index + 1 < len(times) else line_end
    parts.append(f"{{\\k{max(1, int(round((until - word.start) * 100)))}}}{text}")
  return " ".join(parts)


def _spaced(parts: list[str], gap: float) -> str:
  """Words joined by a space, widened by `gap` px (letter spacing applied to the space only, matching
  subtitle_metrics.line_layout)."""
  if gap <= 0:
    return " ".join(parts)
  return f"{{\\fsp{gap:.2f}}} {{\\fsp0}}".join(parts)


def _fit_lines(lines: list[list[TimedWord]], geometry: _Geometry) -> list[list[TimedWord]]:
  """Enlarged active_word: the reserved room widens the line, which must never exceed its area, so it
  is cut earlier."""
  track = geometry.track
  if track.mode != "active_word" or track.active_scale <= 1.0 or geometry.zone_width <= 0:
    return lines
  fitted: list[list[TimedWord]] = []
  for line in lines:
    current: list[TimedWord] = []
    for word in line:
      candidate = current + [word]
      width, _ = geometry.layout([geometry.shown(w) for w in candidate])
      if current and width > geometry.zone_width:
        fitted.append(current)
        current = [word]
      else:
        current = candidate
    fitted.append(current)
  return fitted


def _hidden(text: str, geometry: _Geometry) -> str:
  """Makes a word transparent WITHOUT changing the layout; the shadow's alpha (BackColour) is restored
  as the style defines it."""
  shadow = geometry.track.shadow
  shadow_alpha = int(round((1.0 - shadow.opacity) * 255)) if shadow else 0
  return f"{{\\1a&HFF&\\3a&HFF&\\4a&HFF&}}{text}{{\\1a&H00&\\3a&H00&\\4a&H{shadow_alpha:02X}&}}"


# ── Modes ───────────────────────────────────────────────────────────────────

def _plain_or_fill_events(line: list[TimedWord], start: float, end: float, offset: float,
                          geometry: _Geometry) -> list[str]:
  track = geometry.track
  shown = [geometry.shown(w) for w in line]
  if track.mode == "karaoke_fill":
    text, style, fade = _karaoke_text(shown, line, end - offset), KARAOKE_STYLE, _fade(track, KARAOKE_FADE_MS)
  else:
    text, style, fade = " ".join(shown), TEXT_STYLE, _fade(track, PLAIN_FADE_MS)
  total, _ = geometry.layout(shown)
  events = _line_box_event(start, end, geometry, (-total / 2, total), fade)
  events.append(_dialogue(LAYER_TEXT, start, end, style, f"{_position(geometry, fade)}{text}"))
  return events


def _active_word_events(line: list[TimedWord], start: float, end: float, offset: float,
                        geometry: _Geometry) -> list[str]:
  """One slice per word: the whole line with fixed positions, the current word highlighted until the
  next one starts (the last one until the line ends). Animated or enlarged highlighting redraws the
  word on a layer above, around its own centre, and hides the original; otherwise an inline colour."""
  track = geometry.track
  shown = [geometry.shown(w) for w in line]
  total, boxes = geometry.layout(shown)
  gap = geometry.gap(shown)
  highlight = track.highlight_style
  scale = track.active_scale
  overlay = track.animated or scale > 1.0
  line_fade = _fade(track, ACTIVE_LINE_FADE_MS)
  events = _line_box_event(start, end, geometry, (-total / 2, total), line_fade)
  normal, active = _bgr(track.style.color), _bgr(track.highlight_color)
  for index, word in enumerate(line):
    slice_start = start if index == 0 else max(offset + word.start, start)
    slice_end = end if index + 1 == len(line) else min(offset + line[index + 1].start, end)
    if slice_end <= slice_start:
      continue
    fade = line_fade if index == 0 else ""
    box = boxes[index]
    if highlight.type == "box":
      events.append(_box_event(
        LAYER_WORD_BOX, slice_start, slice_end, geometry, geometry.center_x, box.left, box.width,
        highlight.box_color, highlight.box_opacity, highlight.box_radius, highlight.box_padding,
        _scale_tags(1.0, track.animated), scale if overlay else 1.0,
      ))
    parts = list(shown)
    if overlay:
      parts[index] = _hidden(shown[index], geometry)
    elif highlight.type == "color":
      parts[index] = f"{{\\1c{active}&}}{shown[index]}{{\\1c{normal}&}}"
    events.append(_dialogue(LAYER_TEXT, slice_start, slice_end, TEXT_STYLE, f"{_position(geometry, fade)}{_spaced(parts, gap)}"))
    if overlay:
      center = int(round(geometry.center_x + box.left + box.width / 2))
      color = f"\\1c{active}&" if highlight.type == "color" else ""
      tags = f"{{\\an{CENTER_ALIGNMENT}\\pos({center},{geometry.center_y}){_scale_tags(scale, track.animated)}{color}}}"
      events.append(_dialogue(LAYER_ACTIVE_WORD, slice_start, slice_end, TEXT_STYLE, f"{tags}{shown[index]}"))
  return events


def _word_reveal_events(line: list[TimedWord], start: float, end: float, offset: float,
                        geometry: _Geometry) -> list[str]:
  """Groups of `words_per_group` words: each appears with a small pop from its own centre when spoken,
  at its final place, without moving earlier ones; the next group replaces the current one. The pill
  follows the newest word, with the same pop and centre."""
  track = geometry.track
  size = track.words_per_group
  highlight = track.highlight_style
  groups = [line[i:i + size] for i in range(0, len(line), size)]
  pop = _scale_tags(1.0, track.animated)
  events: list[str] = []
  for group_index, group in enumerate(groups):
    group_start = max(offset + group[0].start, start)
    group_end = end if group_index + 1 == len(groups) else min(offset + groups[group_index + 1][0].start, end)
    if group_end <= group_start:
      continue
    shown = [geometry.shown(w) for w in group]
    total, boxes = geometry.layout(shown)
    events += _line_box_event(group_start, group_end, geometry, (-total / 2, total), "")
    for index, word in enumerate(group):
      word_start = max(offset + word.start, group_start)
      if group_end <= word_start:
        continue
      box = boxes[index]
      center = int(round(geometry.center_x + box.left + box.width / 2))
      position = f"{{\\an{CENTER_ALIGNMENT}\\pos({center},{geometry.center_y}){pop}}}"
      events.append(_dialogue(LAYER_TEXT, word_start, group_end, TEXT_STYLE, f"{position}{shown[index]}"))
      if highlight.type == "box":
        next_start = group_end if index + 1 == len(group) else max(offset + group[index + 1].start, word_start)
        if next_start > word_start:
          events.append(_box_event(
            LAYER_WORD_BOX, word_start, min(next_start, group_end), geometry, geometry.center_x, box.left, box.width,
            highlight.box_color, highlight.box_opacity, highlight.box_radius, highlight.box_padding, pop,
          ))
  return events


def _clip_events(captions: ClipCaptions, geometry: _Geometry, offset: float, window: tuple[float, float]) -> list[str]:
  track = geometry.track
  lines = _fit_lines(split_lines(list(captions.words), track.max_words_per_line), geometry)
  events: list[str] = []
  for index, line in enumerate(lines):
    start = offset + line[0].start
    hold_end = offset + line[-1].end + LINE_HOLD_SECONDS
    next_start = offset + lines[index + 1][0].start if index + 1 < len(lines) else hold_end
    end = min(hold_end, next_start, window[1])
    start = max(start, window[0])
    if end <= start:
      continue
    if track.mode == "active_word":
      events += _active_word_events(line, start, end, offset, geometry)
    elif track.mode == "word_reveal":
      events += _word_reveal_events(line, start, end, offset, geometry)
    else:
      events += _plain_or_fill_events(line, start, end, offset, geometry)
  return events


def build_ass(scene: Scene, track: SubtitleTrack, captions: list[ClipCaptions]) -> str:
  windows = clip_windows(scene)
  shown = display_windows(windows)
  geometry = _geometry(scene, track)
  lines = _header(scene, track)
  for clip_captions in captions:
    index = clip_captions.clip_index
    if not scene.timeline[index].subtitles_enabled:
      continue
    lines += _clip_events(clip_captions, geometry, windows[index].start, shown[index])
  return "\n".join(lines) + "\n"
