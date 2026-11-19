"""Génération du fichier de sous-titres ASS (libass, filtre `subtitles`)
à partir des mots horodatés de chaque clip — fonction pure.

- Résolution du script = canevas (PlayResX/Y) : la zone et la taille de la
  piste se convertissent avec les mêmes règles que tout le reste (portrait
  comme paysage).
- Quatre modes (`track.mode`), chacun avec SON animation intégrée (`track.animated`
  = False : rendu totalement statique) :
  · plain         : une phrase (une ligne) à la fois ; fondu simple ;
  · karaoke_fill  : balises \\k, le mot prononcé passe de la couleur normale
                    (SecondaryColour) à `highlight_color` et y reste ; fondu rapide ;
  · active_word   : la ligne entière (fondu), seul le mot en cours est mis en avant
                    (couleur, ou pastille derrière lui), avec un léger pop centré sur
                    lui à chaque changement de mot ; `active_scale` le grossit ;
  · word_reveal   : les mots apparaissent quand ils sont prononcés, par groupes de
                    `words_per_group` ; petit pop de chaque mot depuis son propre
                    centre ; pastille éventuelle derrière le mot qui vient d'apparaître.
- RÈGLE ABSOLUE : une animation ne déplace jamais la mise en page. Les positions des
  mots sont calculées UNE fois (subtitle_metrics) ; on n'anime que l'opacité, ou la
  taille de l'élément mis en avant autour de SON PROPRE centre (\\an5 + \\pos au
  centre du mot : libass met à l'échelle autour de l'ancre). Le mot actif grossi est
  une couche séparée au-dessus de la ligne ; son original, dessous, est masqué
  (transparent, pas supprimé : la ligne ne bouge pas).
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
from .subtitle_metrics import line_layout, reserved_gap, vertical_extent
from .timing import clip_windows, display_windows

# Une ligne reste affichée au plus ce temps après son dernier mot.
LINE_HOLD_SECONDS = 0.3
KARAOKE_STYLE = "Karaoke"
TEXT_STYLE = "Text"
CENTER_ALIGNMENT = 5  # \an5 : ancrage au centre
# Durées d'animation (ms) — courtes, jamais plus de ~150 ms.
KARAOKE_FADE_MS = 100
PLAIN_FADE_MS = 150
ACTIVE_LINE_FADE_MS = 120
POP_MS = 120
POP_FROM_SCALE = 0.85  # le pop part de 85 % de la taille finale
BEZIER_CIRCLE = 0.5523  # contrôle d'un quart de cercle en Bézier cubique

LAYER_LINE_BOX, LAYER_WORD_BOX, LAYER_TEXT, LAYER_ACTIVE_WORD = 0, 1, 2, 3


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
  zone_width: int = 0  # px

  def gap(self, shown: list[str]) -> float:
    """Écart ajouté à chaque espace de la ligne : place du mot actif grossi
    (active_word, active_scale > 1) ; 0 ailleurs."""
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


# ── Briques d'événements ────────────────────────────────────────────────────

def _fade(track: SubtitleTrack, milliseconds: int) -> str:
  return f"\\fad({milliseconds},0)" if track.animated else ""


def _scale_tags(final: float, animated: bool) -> str:
  """Taille finale `final` (1.0 = normale) autour du centre de l'élément ; animé :
  part de POP_FROM_SCALE × final et y arrive en POP_MS."""
  end = int(round(final * 100))
  if animated:
    start = int(round(final * POP_FROM_SCALE * 100))
    return f"\\fscx{start}\\fscy{start}\\t(0,{POP_MS},\\fscx{end}\\fscy{end})"
  return f"\\fscx{end}\\fscy{end}" if end != 100 else ""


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
               color: str, opacity: float, radius: float, padding: float, tags: str, scale: float = 1.0) -> str:
  """Pastille/fond couvrant [left, left+width] (relatif à center_x), de la hauteur
  d'une ligne de texte, agrandie de la marge et du contour. `scale` : la zone de
  texte est celle d'un mot grossi (centrée sur lui : le centre vertical de la ligne
  grossit aussi autour du centre de la cellule). `tags` : animation (pop/fondu) —
  l'origine est le centre de la pastille, donc le centre du mot."""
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
  """Mots joints par un espace, élargi de `gap` px (espacement de lettres appliqué
  à l'espace seul : la mise en page est celle de subtitle_metrics.line_layout)."""
  if gap <= 0:
    return " ".join(parts)
  return f"{{\\fsp{gap:.2f}}} {{\\fsp0}}".join(parts)


def _fit_lines(lines: list[list[TimedWord]], geometry: _Geometry) -> list[list[TimedWord]]:
  """active_word grossi : l'écart réservé élargit la ligne ; elle ne doit jamais
  dépasser la zone -> coupée plus tôt (au plus de mots tenant dans la zone)."""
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
  """Mot rendu transparent SANS changer la mise en page (largeur conservée) ;
  l'alpha de l'ombre (BackColour) est restauré tel que le style l'a défini."""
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
  """Une tranche par mot : la ligne entière (positions immuables), le mot courant
  mis en avant jusqu'au début du mot suivant (le dernier : jusqu'à la fin de la
  ligne). Mise en avant animée ou grossie : le mot est redessiné dans une couche
  au-dessus, à sa position mesurée, autour de son propre centre ; son original,
  dessous, est masqué. Sinon (statique, sans grossissement) : simple couleur inline."""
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
  """Groupes de `words_per_group` mots : chaque mot apparaît (petit pop depuis son
  propre centre) quand il est prononcé, à sa place définitive dans le groupe, sans
  déplacer les précédents ; le groupe suivant remplace le groupe en cours. Pastille
  (box) : derrière le mot qui vient d'apparaître, jusqu'au mot suivant ; elle
  apparaît avec le même pop, depuis le même centre."""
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
