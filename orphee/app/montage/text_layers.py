"""Texte résolu -> superpositions ffmpeg (animations, typewriter, fenêtre
d'affichage). Techniques du moteur historique : une image PNG par texte,
`overlay` + `enable`, opacité par `fade ... alpha=1`, glissement par une
expression de position dépendant de `t`."""
from dataclasses import dataclass

from .constants import DEFAULT_ANIMATION_SECONDS, SLIDE_DISTANCE_RATIO
from .geometry import height_px, x_px, y_px
from .plan import PngSpec, TextOverlay
from .scene import Animation, Canvas, TextDest, TextStyle


class PngNamer:
  """Noms de fichiers PNG uniques et déterministes pour un plan de rendu."""

  def __init__(self) -> None:
    self._count = 0

  def next_name(self) -> str:
    self._count += 1
    return f"text_{self._count}.png"


@dataclass(frozen=True)
class TextPlacement:
  """Un texte prêt à dessiner : variables résolues, fenêtre en temps absolu."""
  text: str
  dest: TextDest
  style: TextStyle
  animation: Animation
  start: float
  end: float


def enable_between(start: float, end: float) -> str:
  return f"between(t,{start:.4f},{end:.4f})"


def fade_in_filter(start: float, duration: float) -> str:
  return f"fade=t=in:st={start:.4f}:d={duration:.4f}:alpha=1"


def fade_out_filter(start: float, duration: float) -> str:
  return f"fade=t=out:st={start:.4f}:d={duration:.4f}:alpha=1"


def animation_seconds(animation: Animation) -> float:
  return animation.duration if animation.duration is not None else DEFAULT_ANIMATION_SECONDS[animation.type]


def aligned_x(band_x: int, band_w: int, align: str) -> str:
  """Expression x alignant l'image (largeur overlay_w) dans la bande."""
  if align == "left":
    return str(band_x)
  if align == "right":
    return f"{band_x}+{band_w}-overlay_w"
  return f"{band_x}+({band_w}-overlay_w)/2"


def slide_expr(base: str, start: float, duration: float, distance: int, sign: int) -> str:
  """Position qui rejoint `base` en `duration` secondes depuis `distance` px
  (sign=-1 : depuis la gauche/le haut, +1 : depuis la droite/le bas)."""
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
  """Superpositions d'un texte selon son animation. Le typewriter doit
  avoir été rabattu sur `fade` en amont si le texte résolu est trop long."""
  if placement.end <= placement.start or not placement.text.strip():
    return []
  dest = placement.dest
  band_x, band_w = x_px(dest.x, canvas), x_px(dest.w, canvas)
  base_y = str(y_px(dest.y, canvas))
  base_x = aligned_x(band_x, band_w, dest.align)
  kind = placement.animation.type
  duration = min(animation_seconds(placement.animation), placement.end - placement.start)

  if kind == "typewriter":
    return _typewriter(placement, canvas, namer, base_x, base_y, band_w, duration)

  png = png_spec(namer, placement.text, placement.style, canvas, band_w, dest.align)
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


def _typewriter(placement: TextPlacement, canvas: Canvas, namer: PngNamer, x: str, y: str,
                band_w: int, duration: float) -> list[TextOverlay]:
  """Une image par préfixe, chacune affichée pendant duration/N secondes,
  le texte complet restant jusqu'à la fin de la fenêtre."""
  text = placement.text
  count = len(text)
  step = duration / count
  overlays = []
  for index in range(count):
    on = placement.start + index * step
    off = placement.end if index == count - 1 else placement.start + (index + 1) * step
    png = png_spec(namer, text[: index + 1], placement.style, canvas, band_w, placement.dest.align)
    overlays.append(TextOverlay(png=png, x=x, y=y, enable=enable_between(on, off), opacity=placement.style.opacity))
  return overlays
