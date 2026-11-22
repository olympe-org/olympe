"""Presets de scène — fichiers JSON versionnés dans montage/presets/.

Un preset est une scène SANS sources : tout sauf la timeline, plus un
gabarit de clip (`clip_template`) appliqué à chaque source ajoutée. Les
textes utilisent des variables ({{title}}...) plutôt que du texte en dur."""
import json
import os
from functools import lru_cache
from typing import Annotated, Literal, Optional

from pydantic import Field

from .constants import MAX_SLOTS_PER_CLIP, MAX_SUBTITLE_TRACKS
from .scene import (
  Audio, Background, BackgroundBlur, Canvas, ClipSource, Clip, Component, RankedItem, RankedList, Scene,
  SceneTransition, Slot, SubtitleTrack, TextElement, Transition, VideoMargin, Watermark, _Model,
)

PRESETS_DIR = os.path.join(os.path.dirname(__file__), "presets")

# Libellé des items générés pour une ranked_list vide (variable résolue par
# le clip lié à l'item).
AUTO_ITEM_TITLE = "{{title}}"


# Fields that belong to ONE extract: never part of a template.
_PER_CLIP_FIELDS = {"source", "title", "subtitle", "rank_marker"}


class ClipTemplate(_Model):
  slots: Annotated[list[Slot], Field(min_length=1, max_length=MAX_SLOTS_PER_CLIP)]
  texts: list[TextElement] = []
  subtitles_enabled: bool = False
  transition_in: Optional[Transition] = None
  audio: Audio = Audio()


class SceneTemplate(_Model):
  version: Literal[1] = 1
  canvas: Canvas
  background: Background = BackgroundBlur()
  video_margin: VideoMargin = VideoMargin()
  transition: SceneTransition = SceneTransition()
  watermark: Watermark = Watermark()
  texts: list[TextElement] = []
  subtitles: Annotated[list[SubtitleTrack], Field(max_length=MAX_SUBTITLE_TRACKS)] = []
  components: list[Component] = []
  clip_template: ClipTemplate


class ScenePreset(_Model):
  id: str
  name: str
  description: str
  category: Literal["classic", "clipper", "landscape"]
  template: SceneTemplate


def _countdown_items(clip_count: int) -> list[RankedItem]:
  """Items d'un « Top » : rang 1 en haut, joué en DERNIER (la timeline va
  du rang N au rang 1, dans l'ordre de la liste)."""
  return [
    RankedItem(rank=str(rank), title=AUTO_ITEM_TITLE, clip=clip_count - rank)
    for rank in range(1, clip_count + 1)
  ]


def _fill_component(component: Component, clip_count: int) -> Component:
  if isinstance(component, RankedList) and not component.items and not component.from_clips:
    return component.model_copy(update={"items": _countdown_items(clip_count)})
  return component


def scene_from_preset(preset: ScenePreset, sources: list[ClipSource]) -> Scene:
  """Scène complète : le gabarit de clip appliqué à chaque source, dans
  l'ordre donné ; les ranked_list vides reçoivent un item par clip."""
  template = preset.template
  clip_fields = template.clip_template.model_dump()
  timeline = [Clip.model_validate({**clip_fields, "source": source.model_dump()}) for source in sources]
  return Scene(
    version=template.version, canvas=template.canvas, background=template.background,
    video_margin=template.video_margin, transition=template.transition, watermark=template.watermark,
    texts=template.texts, subtitles=template.subtitles,
    components=[_fill_component(c, len(sources)) for c in template.components],
    timeline=timeline,
  )


@lru_cache(maxsize=1)
def load_presets() -> tuple[ScenePreset, ...]:
  presets = []
  for filename in sorted(os.listdir(PRESETS_DIR)):
    if filename.endswith(".json"):
      with open(os.path.join(PRESETS_DIR, filename), encoding="utf-8") as f:
        presets.append(ScenePreset.model_validate(json.load(f)))
  return tuple(presets)


def get_preset(preset_id: str) -> Optional[ScenePreset]:
  return next((p for p in load_presets() if p.id == preset_id), None)


def template_from_scene(scene: Scene) -> SceneTemplate:
  """Preset personnel : la scène SANS ses sources — gabarit de clip = le 1er
  clip (sans source), ranked_list vidées (leurs items citent des clips)."""
  clip_template = ClipTemplate.model_validate(scene.timeline[0].model_dump(exclude=_PER_CLIP_FIELDS))
  components = [
    c.model_copy(update={"items": []}) if isinstance(c, RankedList) else c for c in scene.components
  ]
  return SceneTemplate(
    version=scene.version, canvas=scene.canvas, background=scene.background, video_margin=scene.video_margin,
    transition=scene.transition, watermark=scene.watermark, texts=scene.texts,
    subtitles=scene.subtitles, components=components, clip_template=clip_template,
  )
