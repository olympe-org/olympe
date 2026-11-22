"""The items of a ranking (`ranked_list`): those written in the scene, or — with `from_clips` —
derived from the extracts (each clip's title, subtitle and marker).

Place 1 is at the top and plays LAST: the timeline goes from the last place to the 1st, so the item
of the clip at index i is place (n - i). A place not played yet only shows its marker."""
from .constants import DEFAULT_RANK_MARKER_SUFFIX
from .scene import RankedItem, RankedList, Scene


def default_rank_marker(place: int) -> str:
  return f"{place}{DEFAULT_RANK_MARKER_SUFFIX}"


def items_from_clips(scene: Scene) -> list[RankedItem]:
  count = len(scene.timeline)
  items = []
  for place in range(1, count + 1):
    index = count - place
    clip = scene.timeline[index]
    items.append(RankedItem(
      rank=clip.rank_marker if clip.rank_marker else default_rank_marker(place),
      title=clip.title or "", subtitle=clip.subtitle or None, clip=index,
    ))
  return items


def resolved_items(scene: Scene, component: RankedList) -> list[RankedItem]:
  return items_from_clips(scene) if component.from_clips else list(component.items)


def resolved_component(scene: Scene, component: RankedList) -> RankedList:
  """The component with its items derived from the extracts (unchanged otherwise)."""
  if not component.from_clips:
    return component
  return component.model_copy(update={"items": items_from_clips(scene)})
