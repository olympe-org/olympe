"""Preview: one PNG of a scene at time t, with the very engine of the final render. To stay fast only
the clips visible then are decoded; the others become a neutral background of the same duration,
so all times are unchanged."""
from dataclasses import replace

from .plan import ClipMedia
from .scene import Scene
from .timing import clip_windows


def visible_clip_indexes(scene: Scene, at: float) -> set[int]:
  """Clips on screen at `at` (two during a fade)."""
  windows = clip_windows(scene)
  visible = {w.index for w in windows if w.start <= at < w.end}
  return visible or {windows[-1].index}


def preview_media(scene: Scene, media: list[ClipMedia], at: float) -> list[ClipMedia]:
  visible = visible_clip_indexes(scene, at)
  return [m if index in visible else replace(m, path=None, seek=0.0) for index, m in enumerate(media)]
