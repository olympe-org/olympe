"""projects/states.py: validation of the (versioned) step states, the scene draft, a selection's passages and the analysis range. No database."""
import pytest

from app import config
from app.projects import constants, states
from app.projects.errors import ProjectValidationError


def _paths(error: ProjectValidationError) -> list[str]:
  return [issue.path for issue in error.issues]


def test_a_state_is_normalized_and_stamped_with_its_schema_version():
  state = states.validate_state("montage", {"schema_version": 1, "preset_id": "top", "publish_language": "en", "ui": {"zoom": 2}})
  assert state == {"schema_version": 1, "preset_id": "top", "publish_language": "en", "ui": {"zoom": 2}}


def test_a_state_without_the_current_schema_version_is_refused():
  for raw in ({"ui": {}}, {"schema_version": 0}, {"schema_version": 2}):
    with pytest.raises(ProjectValidationError) as e:
      states.validate_state("source", raw)
    assert _paths(e.value) == ["states.source.schema_version"]


def test_unknown_fields_wrong_types_and_unknown_steps_are_reported_with_their_path():
  with pytest.raises(ProjectValidationError) as e:
    states.validate_state("launch", {"schema_version": 1, "title": 5, "surprise": True})
  assert set(_paths(e.value)) == {"states.launch.title", "states.launch.surprise"}
  with pytest.raises(ProjectValidationError) as e:
    states.validate_state("done", {"schema_version": 1})
  assert _paths(e.value) == ["states.done"]
  with pytest.raises(ProjectValidationError):
    states.validate_state("source", ["pas", "un", "objet"])


def test_publish_language_must_look_like_a_language_code():
  with pytest.raises(ProjectValidationError):
    states.validate_state("launch", {"schema_version": 1, "publish_language": "français !"})
  assert states.validate_state("launch", {"schema_version": 1, "publish_language": "pt-BR"})["publish_language"] == "pt-BR"


def test_the_free_ui_part_is_bounded_in_depth_and_in_size(monkeypatch):
  deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": 1}}}}}}}}}
  with pytest.raises(ProjectValidationError) as e:
    states.validate_state("source", {"schema_version": 1, "ui": deep})
  assert "imbrication" in e.value.issues[0].message
  monkeypatch.setattr(config, "PROJECT_STATE_MAX_BYTES", 100)
  with pytest.raises(ProjectValidationError) as e:
    states.validate_state("source", {"schema_version": 1, "ui": {"blob": "x" * 200}})
  assert "volumineux" in e.value.issues[0].message


def test_a_scene_draft_needs_the_current_scene_version_and_a_bounded_size(monkeypatch):
  assert states.validate_scene_draft({"version": 1, "timeline": []}) == {"version": 1, "timeline": []}   # incomplete: allowed
  with pytest.raises(ProjectValidationError):
    states.validate_scene_draft({"version": 2})
  with pytest.raises(ProjectValidationError):
    states.validate_scene_draft("pas une scène")
  monkeypatch.setattr(config, "PROJECT_SCENE_MAX_BYTES", 50)
  with pytest.raises(ProjectValidationError):
    states.validate_scene_draft({"version": 1, "texts": ["x" * 100]})


def test_segments_are_sorted_non_overlapping_and_inside_the_video():
  assert states.validate_segments([{"start": 10, "end": 20.12345}, {"start": 30, "end": 40}], 60) == [
    {"start": 10.0, "end": 20.123}, {"start": 30.0, "end": 40.0}]
  for bad in ([], None, [{"start": 5, "end": 5}], [{"start": 20, "end": 30}, {"start": 10, "end": 25}],
              [{"start": 10, "end": 90}], [{"start": -1, "end": 5}], [{"start": 0, "end": 5, "extra": 1}]):
    with pytest.raises(ProjectValidationError):
      states.validate_segments(bad, 60)
  assert states.validate_segments([{"start": 0, "end": 999}], None)        # unknown duration: no upper bound


def test_too_many_segments_are_refused(monkeypatch):
  monkeypatch.setattr(config, "PROJECT_MAX_SEGMENTS", 2)
  with pytest.raises(ProjectValidationError):
    states.validate_segments([{"start": i, "end": i + 0.5} for i in range(3)], None)


def test_the_analysis_range_goes_by_pairs_and_stays_in_the_video():
  states.validate_analysis_range(None, None, 100)
  states.validate_analysis_range(10, 90, 100)
  for start, end in ((10, None), (None, 10), (50, 40), (-1, 5), (0, 200)):
    with pytest.raises(ProjectValidationError):
      states.validate_analysis_range(start, end, 100)


def test_the_front_vocabulary_matches_the_router_literals():
  from app.routers import projects as router
  assert router.ProjectType.__args__ == constants.TYPES
  assert router.ProjectStep.__args__ == constants.STEPS
  assert router.ProjectStatus.__args__ == constants.STATUSES
  from app.routers import videos
  from app.videos.constants import SHARE_DURATIONS
  assert videos.ShareDuration.__args__ == SHARE_DURATIONS
