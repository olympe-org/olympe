"""Calculs de temps purs sur la timeline : durée de chaque clip, durée des
transitions, position de chaque clip dans la vidéo finale.

Une transition `fade` de durée d fait CHEVAUCHER le clip avec le précédent
pendant d secondes : la vidéo finale dure donc somme(durées) - somme(d)."""
from dataclasses import dataclass
from typing import Optional

from .constants import DEFAULT_FADE_SECONDS
from .scene import Clip, Scene, SceneTransition


def clip_duration(clip: Clip) -> float:
  return clip.source.end - clip.source.start


def transition_seconds(clip: Clip, is_first: bool, scene_transition: Optional[SceneTransition] = None) -> float:
  """Overlap with the previous clip (0 for a cut or the first clip).

  The clip's own `transition_in`, if any, wins over the scene's transition (which applies to every clip from the 2nd on)."""
  if is_first:
    return 0.0
  transition = clip.transition_in
  if transition is None:
    return scene_transition.duration if scene_transition is not None and scene_transition.enabled else 0.0
  if transition.type != "fade":
    return 0.0
  return transition.duration if transition.duration is not None else DEFAULT_FADE_SECONDS


@dataclass(frozen=True)
class ClipWindow:
  """Position d'un clip dans la vidéo finale."""
  index: int
  start: float       # début (inclut le fondu d'entrée éventuel)
  end: float         # fin
  fade_in: float     # chevauchement avec le clip précédent

  @property
  def duration(self) -> float:
    return self.end - self.start


def clip_windows(scene: Scene) -> list[ClipWindow]:
  windows: list[ClipWindow] = []
  cursor = 0.0
  for index, clip in enumerate(scene.timeline):
    fade_in = transition_seconds(clip, is_first=index == 0, scene_transition=scene.transition)
    start = cursor - fade_in
    end = start + clip_duration(clip)
    windows.append(ClipWindow(index=index, start=start, end=end, fade_in=fade_in))
    cursor = end
  return windows


def total_duration(scene: Scene) -> float:
  windows = clip_windows(scene)
  return windows[-1].end if windows else 0.0


def display_windows(windows: list[ClipWindow]) -> list[tuple[float, float]]:
  """Fenêtre où chaque clip est considéré « en cours » pour les textes et la
  ranked_list : sans chevauchement, la frontière d'un fondu étant placée au
  milieu de celui-ci (jamais deux titres de clip affichés à la fois)."""
  bounds = [0.0] + [w.start + w.fade_in / 2 for w in windows[1:]] + [windows[-1].end if windows else 0.0]
  return [(bounds[i], bounds[i + 1]) for i in range(len(windows))]
