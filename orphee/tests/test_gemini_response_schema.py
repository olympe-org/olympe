from google.genai import types

from app.services.gemini_clipper import _CONTENT_SCHEMA, _RESPONSE_SCHEMA, _SEGMENT_SCHEMA
from app.services.prompts.clipper_moments import CATEGORY_LABELS, FORMATS


def test_response_schema_top_level_requires_contents_array():
  assert _RESPONSE_SCHEMA.type == types.Type.OBJECT
  assert "contents" in _RESPONSE_SCHEMA.properties
  assert _RESPONSE_SCHEMA.required == ["contents"]
  assert _RESPONSE_SCHEMA.properties["contents"].type == types.Type.ARRAY


def test_content_schema_format_enum_matches_python_formats():
  assert set(_CONTENT_SCHEMA.properties["format"].enum) == set(FORMATS)


def test_content_schema_category_enum_matches_python_labels():
  assert set(_CONTENT_SCHEMA.properties["category"].enum) == set(CATEGORY_LABELS.values())


def test_content_schema_score_is_integer():
  assert _CONTENT_SCHEMA.properties["score"].type == types.Type.INTEGER


def test_content_schema_required_fields():
  assert set(_CONTENT_SCHEMA.required) == {
    "format", "segments", "category",
    "display_title", "display_description", "publish_title", "publish_hook", "publish_description",
    "score",
  }


def test_segment_schema_requires_start_end_and_visuals():
  # v3 (brief qualité) : start_visual/end_visual obligatoires, pour que
  # l'étape verify ait quelque chose à comparer au clip réel.
  assert _SEGMENT_SCHEMA.type == types.Type.OBJECT
  assert set(_SEGMENT_SCHEMA.required) == {"start", "end", "start_visual", "end_visual"}
  assert _SEGMENT_SCHEMA.properties["start"].type == types.Type.NUMBER
  assert _SEGMENT_SCHEMA.properties["start_visual"].type == types.Type.STRING
