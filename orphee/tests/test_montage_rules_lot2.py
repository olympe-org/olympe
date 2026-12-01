"""Lot 2, montage limits and sources."""
import pytest

from app import config
from app.montage.errors import SceneValidationError
from app.montage.launch import validate_for_launch
from app.montage.limits import SceneLimits
from app.montage.validation import parse_scene
from montage_fixtures import clip, ranked_list, scene


def test_the_defaults_are_ten_clips_and_ten_minutes():
  limits = SceneLimits()
  assert (limits.max_clips, limits.max_total_seconds) == (10, 600)
  parse_scene(scene(clips=[clip(0, 2) for _ in range(10)]), limits)
  for too_much in (scene(clips=[clip(0, 2) for _ in range(11)]), scene(clips=[clip(0, 601)])):
    with pytest.raises(SceneValidationError):
      parse_scene(too_much, limits)


def _ranking(count):
  return scene(clips=[clip(0, 2, title=f"t{i}") for i in range(count)], components=[ranked_list([], from_clips=True)])


async def test_a_ranking_needs_three_extracts_to_be_launched_but_not_to_be_validated():
  parse_scene(_ranking(2), SceneLimits())                       # preview, validate, project being edited
  with pytest.raises(SceneValidationError) as error:
    await validate_for_launch({"id": "u"}, _ranking(2), SceneLimits())
  assert "au moins 3 extraits" in error.value.issues[0].message and error.value.issues[0].path == "timeline"
  assert await validate_for_launch({"id": "u"}, _ranking(3), SceneLimits())
  assert await validate_for_launch({"id": "u"}, scene(clips=[clip(0, 2)]), SceneLimits())


def test_the_config_publishes_the_rules_and_the_sources(api, monkeypatch):
  body = api.get("/montage/config").json()
  assert body["montage_rules"] == {
    "compilation": {"min": 1, "max": 10}, "ranking": {"min": 3, "max": 10},
    "vertical_warning_seconds": 180, "default_passage_seconds": 30,
  }
  assert [s["id"] for s in body["supported_sources"]] == ["youtube", "twitch", "tiktok"]
  monkeypatch.setattr(config, "SUPPORTED_SOURCES", [{"id": "youtube", "label": "YouTube"}])
  assert api.get("/montage/config").json()["supported_sources"] == [{"id": "youtube", "label": "YouTube"}]
