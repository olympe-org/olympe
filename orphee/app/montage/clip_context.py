"""Informations par clip déduites de la scène elle-même (rang, index) et
des métadonnées de sa source (titre, chaîne, lien) — pour les variables."""
from typing import Optional

from ..services.platform import timestamped_link
from .scene import RankedList, Scene
from .variables import ClipVariables


def clip_ranks(scene: Scene) -> list[str]:
  """Rang de chaque clip : celui de l'item de ranked_list qui le cite, sinon
  sa position (1-based) dans la timeline."""
  ranks = [str(index + 1) for index in range(len(scene.timeline))]
  for component in scene.components:
    if isinstance(component, RankedList) and component.from_clips:
      for index in range(len(ranks)):          # `{{rank}}` is the place number, without the marker
        ranks[index] = str(len(ranks) - index)
    elif isinstance(component, RankedList):
      for item in component.items:
        if item.clip is not None:
          ranks[item.clip] = item.rank
  return ranks


def clip_variables(scene: Scene, index: int, title: str, channel: str, url: Optional[str],
                   platform: Optional[str]) -> ClipVariables:
  source = scene.timeline[index].source
  link = (timestamped_link(url, platform, source.start) if url and platform else None) or url or ""
  return ClipVariables(
    title=title or "", channel=channel or "", rank=clip_ranks(scene)[index], index=str(index + 1), source_url=link,
  )
