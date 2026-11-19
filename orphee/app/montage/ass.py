"""Génération du fichier de sous-titres ASS (libass, filtre `subtitles`)
à partir des mots horodatés de chaque clip — fonction pure.

- Résolution du script = canevas (PlayResX/Y) : la zone et la taille de la
  piste se convertissent avec les mêmes règles que tout le reste.
- Karaoké mot à mot : balises \\k ; le mot prononcé passe de la couleur
  normale (SecondaryColour) à la couleur de surlignage (PrimaryColour).
- Temps décalés selon la position de chaque clip dans la timeline (fondus
  compris), bornés à la fenêtre d'affichage du clip."""
from dataclasses import dataclass

from .captions import TimedWord, split_lines
from .fonts import font_family
from .geometry import height_px, rect_px
from .scene import Scene, SubtitleTrack
from .timing import clip_windows, display_windows

# Une ligne reste affichée au plus ce temps après son dernier mot.
LINE_HOLD_SECONDS = 0.3
KARAOKE_STYLE = "Karaoke"
PLAIN_STYLE = "Plain"
CENTER_ALIGNMENT = 5  # \an5 : ancrage au centre


@dataclass(frozen=True)
class ClipCaptions:
  """Mots d'un clip en temps LOCAL (0 = début du clip)."""
  clip_index: int
  words: tuple[TimedWord, ...]
  karaoke: bool


def ass_color(color: str) -> str:
  """0xRRGGBB -> &H00BBGGRR (ordre et opacité ASS)."""
  rgb = color[2:].upper()
  return f"&H00{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}"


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
  return (
    f"Style: {name},{family},{size},{ass_color(primary)},{ass_color(secondary)},{ass_color(track.style.border_color)},"
    f"&H00000000,{-1 if bold else 0},0,0,0,100,100,0,0,1,{outline},0,{CENTER_ALIGNMENT},0,0,0,1"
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
    _style(PLAIN_STYLE, track, scene, style.color, style.color),
    "",
    "[Events]",
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
  ]


def _karaoke_text(line: list[TimedWord], line_end: float) -> str:
  parts = []
  for index, word in enumerate(line):
    until = line[index + 1].start if index + 1 < len(line) else line_end
    parts.append(f"{{\\k{max(1, int(round((until - word.start) * 100)))}}}{_escape(word.text)}")
  return " ".join(parts)


def _clip_events(captions: ClipCaptions, track: SubtitleTrack, offset: float, window: tuple[float, float],
                 position: str) -> list[str]:
  lines = split_lines(list(captions.words), track.max_words_per_line)
  events = []
  for index, line in enumerate(lines):
    start = offset + line[0].start
    hold_end = offset + line[-1].end + LINE_HOLD_SECONDS
    next_start = offset + lines[index + 1][0].start if index + 1 < len(lines) else hold_end
    end = min(hold_end, next_start, window[1])
    start = max(start, window[0])
    if end <= start:
      continue
    if captions.karaoke:
      text, style = _karaoke_text(line, end - offset), KARAOKE_STYLE
    else:
      text, style = " ".join(_escape(w.text) for w in line), PLAIN_STYLE
    events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},{style},,0,0,0,,{position}{text}")
  return events


def build_ass(scene: Scene, track: SubtitleTrack, captions: list[ClipCaptions]) -> str:
  windows = clip_windows(scene)
  shown = display_windows(windows)
  zone = rect_px(track.zone, scene.canvas)
  position = f"{{\\an{CENTER_ALIGNMENT}\\pos({zone.x + zone.w // 2},{zone.y + zone.h // 2})}}"
  lines = _header(scene, track)
  for clip_captions in captions:
    index = clip_captions.clip_index
    if not scene.timeline[index].subtitles_enabled:
      continue
    lines += _clip_events(clip_captions, track, windows[index].start, shown[index], position)
  return "\n".join(lines) + "\n"
