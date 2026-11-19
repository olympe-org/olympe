"""Plan de rendu — la scène RÉSOLUE (pixels, temps absolus, textes avec
variables remplacées), entièrement déterminée et immuable. Produit par
montage/planner.py, consommé par montage/filtergraph.py (commande ffmpeg)
et montage/renderer.py (images PNG des textes)."""
from dataclasses import dataclass, field
from typing import Optional

from .geometry import PixelRect


@dataclass(frozen=True)
class ClipMedia:
  """Fichier vidéo préparé pour un clip (déjà découpé à [start, end])."""
  path: Optional[str]          # None = remplacé par un fond neutre (aperçu sans source)
  width: int
  height: int
  has_audio: bool = True
  seek: float = 0.0            # décalage de lecture dans le fichier (aperçu)


@dataclass(frozen=True)
class PngSpec:
  """Image d'un texte, rendue par services/text_render.py."""
  filename: str
  text: str
  font_key: str
  size_px: int
  color: str
  border_px: int
  border_color: str
  max_width_px: int
  align: str


@dataclass(frozen=True)
class TextOverlay:
  """Une image superposée : position (expressions ffmpeg, peuvent utiliser
  overlay_w/overlay_h), fenêtre d'affichage et filtres d'opacité."""
  png: PngSpec
  x: str
  y: str
  enable: Optional[str]
  alpha_filters: tuple[str, ...] = ()
  opacity: float = 1.0


@dataclass(frozen=True)
class OverlayGroup:
  """Superpositions dessinées sur un calque transparent de la taille de
  `zone` (tout ce qui en sort est rogné), puis posé sur la vidéo."""
  zone: PixelRect
  overlays: tuple[TextOverlay, ...]


@dataclass(frozen=True)
class SlotLayer:
  crop_x: float
  crop_y: float
  crop_w: float
  crop_h: float
  dest: PixelRect


@dataclass(frozen=True)
class ClipPlan:
  media: ClipMedia
  duration: float
  fade_in: float               # chevauchement avec le clip précédent (0 = cut)
  volume: float
  slots: tuple[SlotLayer, ...]


@dataclass(frozen=True)
class BackgroundPlan:
  blur: bool
  color: Optional[str] = None  # 0xRRGGBB si blur=False


@dataclass(frozen=True)
class RenderPlan:
  width: int
  height: int
  fps: int
  duration: float
  background: BackgroundPlan
  clips: tuple[ClipPlan, ...]
  groups: tuple[OverlayGroup, ...] = ()        # composants (ranked_list)
  overlays: tuple[TextOverlay, ...] = ()       # textes de clip puis globaux
  subtitles_file: Optional[str] = None
  fonts_dir: Optional[str] = None
  warnings: tuple[str, ...] = field(default_factory=tuple)

  def png_specs(self) -> list[PngSpec]:
    specs = [o.png for g in self.groups for o in g.overlays] + [o.png for o in self.overlays]
    return specs
