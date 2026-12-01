"""Render plan: the RESOLVED scene (pixels, absolute times, texts with variables replaced), fully
determined and immutable. Built by montage/planner.py, used by filtergraph.py (ffmpeg command) and
renderer.py (text PNGs)."""
from dataclasses import dataclass, field
from typing import Optional

from .geometry import PixelRect
from .title_render import TitleSpec


@dataclass(frozen=True)
class ClipMedia:
  """Video file prepared for a clip, already cut to [start, end]."""
  path: Optional[str]          # None: replaced by a neutral background (preview without a source)
  width: int
  height: int
  has_audio: bool = True
  seek: float = 0.0            # read offset in the file (preview)


@dataclass(frozen=True)
class PngSpec:
  """Image of a text, drawn by services/text_render.py."""
  filename: str
  text: str
  font_key: str
  size_px: int
  color: str
  border_px: int
  border_color: str
  max_width_px: int
  align: str
  # Browser layout (montage/title_render.py); None = historical drawing (services/text_render.py).
  title: Optional[TitleSpec] = None


@dataclass(frozen=True)
class TextOverlay:
  """An overlaid image: position (ffmpeg expressions, may use overlay_w and overlay_h), display window
  and opacity filters."""
  png: PngSpec
  x: str
  y: str
  enable: Optional[str]
  alpha_filters: tuple[str, ...] = ()
  opacity: float = 1.0


@dataclass(frozen=True)
class OverlayGroup:
  """Overlays drawn on a transparent layer of the size of `zone` (anything outside is clipped), then
  placed on the video."""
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
  fade_in: float               # overlap with the previous clip (0 = cut)
  volume: float
  slots: tuple[SlotLayer, ...]


@dataclass(frozen=True)
class BackgroundPlan:
  blur: bool
  color: Optional[str] = None  # 0xRRGGBB when blur=False


@dataclass(frozen=True)
class RenderPlan:
  width: int
  height: int
  fps: int
  duration: float
  background: BackgroundPlan
  clips: tuple[ClipPlan, ...]
  groups: tuple[OverlayGroup, ...] = ()        # components (ranked_list)
  overlays: tuple[TextOverlay, ...] = ()       # clip texts, then global ones
  subtitles_file: Optional[str] = None
  fonts_dir: Optional[str] = None
  warnings: tuple[str, ...] = field(default_factory=tuple)

  def png_specs(self) -> list[PngSpec]:
    specs = [o.png for g in self.groups for o in g.overlays] + [o.png for o in self.overlays]
    return specs
