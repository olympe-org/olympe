"""Aperçu : une seule image PNG d'une scène à l'instant t, avec exactement
le même moteur que le rendu final. Pour rester rapide, seuls les clips
visibles à cet instant sont décodés — les autres sont remplacés par un fond
neutre de même durée (la timeline, donc tous les temps, reste identique)."""
from dataclasses import replace

from .plan import ClipMedia
from .scene import Scene
from .timing import clip_windows


def visible_clip_indexes(scene: Scene, at: float) -> set[int]:
  """Clips à l'écran à l'instant `at` (deux pendant un fondu)."""
  windows = clip_windows(scene)
  visible = {w.index for w in windows if w.start <= at < w.end}
  return visible or {windows[-1].index}


def preview_media(scene: Scene, media: list[ClipMedia], at: float) -> list[ClipMedia]:
  visible = visible_clip_indexes(scene, at)
  return [m if index in visible else replace(m, path=None, seek=0.0) for index, m in enumerate(media)]
