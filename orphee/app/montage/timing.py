"""Pure timeline computations: clip durations, transition durations and each clip's position.

A `fade` of duration d makes a clip OVERLAP the previous one by d seconds, so the final video lasts
sum(durations) - sum(d)."""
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
  """Position of a clip in the final video."""
  index: int
  start: float       # start (including a possible fade in)
  end: float         # end
  fade_in: float     # overlap with the previous clip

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
  """Window in which each clip is "current" for texts and ranked lists: no overlap, the boundary of a
  fade being at its middle, so two clip titles never show at once."""
  bounds = [0.0] + [w.start + w.fade_in / 2 for w in windows[1:]] + [windows[-1].end if windows else 0.0]
  return [(bounds[i], bounds[i + 1]) for i in range(len(windows))]
