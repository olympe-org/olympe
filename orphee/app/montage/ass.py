"""Génération du fichier de sous-titres ASS (libass, filtre `subtitles`)
à partir des mots horodatés de chaque clip — fonction pure.

- Résolution du script = canevas (PlayResX/Y) : la zone et la taille de la
  piste se convertissent avec les mêmes règles que tout le reste (portrait
  comme paysage).
- Quatre modes (`track.mode`) :
  · plain         : une phrase (une ligne) à la fois ;
  · karaoke_fill  : balises \\k, le mot prononcé passe de la couleur normale
                    (SecondaryColour) à `highlight_color` (PrimaryColour) et y reste ;
  · active_word   : la ligne entière, seul le mot en cours est mis en avant
                    (couleur, ou pastille derrière lui) ; la ligne est découpée en
                    tranches, une par mot, qui changent exactement quand le mot
                    suivant commence ;
  · word_reveal   : les mots apparaissent quand ils sont prononcés, par groupes de
                    `words_per_group` ; le groupe suivant remplace le précédent.
- Pastilles et fonds de ligne : dessins vectoriels ASS (rectangles arrondis, couche
  0) derrière le texte (couche 1 ou 2). La position d'un mot dans sa ligne vient de
  subtitle_metrics.py (mesure avec les polices du registre).
- Temps décalés selon la position de chaque clip dans la timeline (fondus
  compris), bornés à la fenêtre d'affichage du clip."""
from dataclasses import dataclass

from .captions import TimedWord, split_lines
from .fonts import font_family
from .geometry import height_px, rect_px
from .scene import Scene, SubtitleTrack
from .subtitle_metrics import line_layout, vertical_extent
from .timing import clip_windows, display_windows

# Une ligne reste affichée au plus ce temps après son dernier mot.
LINE_HOLD_SECONDS = 0.3
KARAOKE_STYLE = "Karaoke"
TEXT_STYLE = "Text"
CENTER_ALIGNMENT = 5  # \an5 : ancrage au centre
APPEAR_MS = 150
POP_START_SCALE = 85  # % : « léger grossissement »
BEZIER_CIRCLE = 0.5523  # contrôle d'un quart de cercle en Bézier cubique

LAYER_LINE_BOX, LAYER_WORD_BOX, LAYER_TEXT = 0, 1, 2


@dataclass(frozen=True)
class ClipCaptions:
  """Mots d'un clip en temps LOCAL (0 = début du clip). Pour une piste traduite,
  ce sont des mots aux temps approximés (captions.approximate_words) : tous les
  modes s'appuient dessus."""
  clip_index: int
  words: tuple[TimedWord, ...]


def ass_color(color: str, opacity: float = 1.0) -> str:
  """0xRRGGBB -> &HAABBGGRR (ordre ASS ; alpha ASS : 00 opaque, FF transparent)."""
  rgb = color[2:].upper()
  alpha = int(round((1.0 - opacity) * 255))
  return f"&H{alpha:02X}{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}"


def _bgr(color: str) -> str:
  """Couleur pour une balise inline (`\\1c{...}&`) : `&HBBGGRR`, sans canal alpha."""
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


# ── Géométrie de la piste ───────────────────────────────────────────────────

@dataclass(frozen=True)
class _Geometry:
  track: SubtitleTrack
  center_x: int
  center_y: int
  fontsize: int      # px, tel qu'écrit dans le style ASS
  outline: int       # px
  scene: Scene

  def shown(self, word: TimedWord) -> str:
    text = _escape(word.text)
    return text.upper() if self.track.uppercase else text

  def px(self, fraction: float) -> int:
    return height_px(fraction, self.scene.canvas)


def _geometry(scene: Scene, track: SubtitleTrack) -> _Geometry:
  zone = rect_px(track.zone, scene.canvas)
  return _Geometry(
    track, zone.x + zone.w // 2, zone.y + zone.h // 2, height_px(track.style.size, scene.canvas),
    height_px(track.style.border, scene.canvas), scene,
  )


# ── Briques d'événements ────────────────────────────────────────────────────

def _appear_tags(track: SubtitleTrack) -> str:
  if track.animation == "fade":
    return f"\\fad({APPEAR_MS},0)"
  if track.animation == "pop":
    return f"\\fscx{POP_START_SCALE}\\fscy{POP_START_SCALE}\\t(0,{APPEAR_MS},\\fscx100\\fscy100)"
  return ""


def _rounded_rect(width: int, height: int, radius: int) -> str:
  """Rectangle arrondi (commandes de dessin ASS), coin haut-gauche à (0, 0)."""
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
               color: str, opacity: float, radius: float, padding: float, appear: str) -> str:
  """Pastille/fond de [left, left+width] (relatif à center_x), de la hauteur d'une
  ligne de texte, agrandie de la marge et du contour."""
  pad = geometry.px(padding) + geometry.outline
  top, bottom = vertical_extent(geometry.track.style.font, geometry.fontsize, geometry.center_y)
  box_w, box_h = int(round(width + 2 * pad)), int(round(bottom - top + 2 * pad))
  cx = int(round(center_x + left + width / 2))
  cy = int(round((top + bottom) / 2))
  path = _rounded_rect(box_w, box_h, geometry.px(radius))
  tags = (
    f"{{\\an{CENTER_ALIGNMENT}\\pos({cx},{cy}){appear}\\p1\\bord0\\shad0\\1c{_bgr(color)}&"
    f"\\1a&H{int(round((1.0 - opacity) * 255)):02X}&}}"
  )
  return _dialogue(layer, start, end, TEXT_STYLE, f"{tags}{path}{{\\p0}}")


def _position(geometry: _Geometry, appear: str) -> str:
  return f"{{\\an{CENTER_ALIGNMENT}\\pos({geometry.center_x},{geometry.center_y}){appear}}}"


def _line_box_event(start: float, end: float, geometry: _Geometry, widths: tuple[float, float], appear: str,
                    center_x: float | None = None) -> list[str]:
  box = geometry.track.line_box
  if box is None:
    return []
  left, width = widths
  return [_box_event(
    LAYER_LINE_BOX, start, end, geometry, geometry.center_x if center_x is None else center_x, left, width,
    box.color, box.opacity, box.radius, box.padding, appear,
  )]


def _karaoke_text(line: list[str], times: list[TimedWord], line_end: float) -> str:
  parts = []
  for index, (text, word) in enumerate(zip(line, times)):
    until = times[index + 1].start if index + 1 < len(times) else line_end
    parts.append(f"{{\\k{max(1, int(round((until - word.start) * 100)))}}}{text}")
  return " ".join(parts)


# ── Modes ───────────────────────────────────────────────────────────────────

def _plain_or_fill_events(line: list[TimedWord], start: float, end: float, offset: float,
                          geometry: _Geometry) -> list[str]:
  track = geometry.track
  shown = [geometry.shown(w) for w in line]
  appear = _appear_tags(track)
  if track.mode == "karaoke_fill":
    text, style = _karaoke_text(shown, line, end - offset), KARAOKE_STYLE
  else:
    text, style = " ".join(shown), TEXT_STYLE
  total, _ = line_layout(track.style.font, geometry.fontsize, shown)
  events = _line_box_event(start, end, geometry, (-total / 2, total), appear)
  events.append(_dialogue(LAYER_TEXT, start, end, style, f"{_position(geometry, appear)}{text}"))
  return events


def _active_word_events(line: list[TimedWord], start: float, end: float, offset: float,
                        geometry: _Geometry) -> list[str]:
  """Une tranche par mot : la ligne entière, le mot courant mis en avant, jusqu'au
  début du mot suivant (le dernier : jusqu'à la fin de la ligne)."""
  track = geometry.track
  shown = [geometry.shown(w) for w in line]
  total, boxes = line_layout(track.style.font, geometry.fontsize, shown)
  appear = _appear_tags(track)
  highlight = track.highlight_style
  events = _line_box_event(start, end, geometry, (-total / 2, total), appear)
  for index, word in enumerate(line):
    slice_start = start if index == 0 else max(offset + word.start, start)
    slice_end = end if index + 1 == len(line) else min(offset + line[index + 1].start, end)
    if slice_end <= slice_start:
      continue
    if highlight.type == "box":
      events.append(_box_event(
        LAYER_WORD_BOX, slice_start, slice_end, geometry, geometry.center_x, boxes[index].left, boxes[index].width,
        highlight.box_color, highlight.box_opacity, highlight.box_radius, highlight.box_padding,
        appear if index == 0 else "",
      ))
      text = " ".join(shown)
    else:
      normal, active = _bgr(track.style.color), _bgr(track.highlight_color)
      text = " ".join(
        f"{{\\1c{active}&}}{part}{{\\1c{normal}&}}" if i == index else part for i, part in enumerate(shown)
      )
    events.append(_dialogue(
      LAYER_TEXT, slice_start, slice_end, TEXT_STYLE, f"{_position(geometry, appear if index == 0 else '')}{text}",
    ))
  return events


def _word_reveal_events(line: list[TimedWord], start: float, end: float, offset: float,
                        geometry: _Geometry) -> list[str]:
  """Groupes de `words_per_group` mots : chaque mot apparaît quand il est prononcé
  (à sa place définitive dans le groupe, sans déplacer les précédents) et le groupe
  est remplacé par le suivant."""
  track = geometry.track
  size = track.words_per_group
  groups = [line[i:i + size] for i in range(0, len(line), size)]
  appear = _appear_tags(track)
  events: list[str] = []
  for group_index, group in enumerate(groups):
    group_start = max(offset + group[0].start, start)
    group_end = end if group_index + 1 == len(groups) else min(offset + groups[group_index + 1][0].start, end)
    if group_end <= group_start:
      continue
    shown = [geometry.shown(w) for w in group]
    total, boxes = line_layout(track.style.font, geometry.fontsize, shown)
    events += _line_box_event(group_start, group_end, geometry, (-total / 2, total), appear)
    for index, word in enumerate(group):
      word_start = max(offset + word.start, group_start)
      if group_end <= word_start:
        continue
      center = geometry.center_x + boxes[index].left + boxes[index].width / 2
      position = f"{{\\an{CENTER_ALIGNMENT}\\pos({int(round(center))},{geometry.center_y}){appear}}}"
      events.append(_dialogue(LAYER_TEXT, word_start, group_end, TEXT_STYLE, f"{position}{shown[index]}"))
  return events


def _clip_events(captions: ClipCaptions, geometry: _Geometry, offset: float, window: tuple[float, float]) -> list[str]:
  track = geometry.track
  lines = split_lines(list(captions.words), track.max_words_per_line)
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
