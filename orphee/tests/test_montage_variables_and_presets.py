"""Variables {{...}} (résolution par clip) et presets versionnés."""
import pytest

from app.montage.limits import SceneLimits
from app.montage.presets import load_presets, get_preset, scene_from_preset
from app.montage.scene import MomentSource, UrlSource
from app.montage.validation import validate_scene
from app.montage.variables import ClipVariables, literal_length, resolve, unknown_variables

LEGACY_THEMES = ("top", "classic", "minimal", "expanded")


def test_resolve_replaces_every_known_variable():
  values = ClipVariables(title="Le clutch", channel="Zerator", rank="3", index="2", source_url="https://y.t/x")
  assert resolve("#{{rank}} {{ title }} — {{channel}} ({{index}}) {{source_url}}", values) == (
    "#3 Le clutch — Zerator (2) https://y.t/x"
  )


def test_unknown_variables_are_listed():
  assert unknown_variables("{{title}} {{auteur}} {{x}}") == ["auteur", "x"]


def test_literal_length_excludes_variable_tags():
  assert literal_length("{{title}}!") == 1


def _sources(count: int, kind: str = "url"):
  if kind == "moment":
    return [MomentSource(moment_id=f"m{i}", start=0, end=5) for i in range(count)]
  return [UrlSource(url=f"https://www.youtube.com/watch?v={i}", start=0, end=5) for i in range(count)]


def test_presets_are_all_loaded_with_unique_ids():
  ids = [p.id for p in load_presets()]
  assert len(ids) == len(set(ids))
  assert set(LEGACY_THEMES) <= set(ids)
  assert {"clipper_video", "clipper_cam_game", "clipper_split", "landscape_simple"} <= set(ids)


@pytest.mark.parametrize("preset", load_presets(), ids=lambda p: p.id)
@pytest.mark.parametrize("clip_count", [1, 5, 7])
def test_every_preset_produces_a_valid_scene(preset, clip_count):
  kind = "moment" if preset.category == "clipper" else "url"
  scene = scene_from_preset(preset, _sources(clip_count, kind))
  assert validate_scene(scene, SceneLimits()) == []
  assert len(scene.timeline) == clip_count


def test_legacy_presets_are_portrait_and_landscape_preset_is_landscape():
  for theme in LEGACY_THEMES:
    assert get_preset(theme).template.canvas.height > get_preset(theme).template.canvas.width
  landscape = get_preset("landscape_simple").template.canvas
  assert (landscape.width, landscape.height) == (1920, 1080)


def test_top_preset_items_count_down_with_last_clip_as_rank_one():
  scene = scene_from_preset(get_preset("top"), _sources(5))
  items = scene.components[0].items
  assert [(i.rank, i.clip) for i in items] == [("1", 4), ("2", 3), ("3", 2), ("4", 1), ("5", 0)]
  assert all(i.title == "{{title}}" for i in items)


def test_presets_use_variables_for_clip_texts():
  for theme in ("classic", "minimal", "expanded"):
    assert get_preset(theme).template.clip_template.texts[0].text == "{{title}}"
