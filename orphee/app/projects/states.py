"""Server-side validation of what a project saves: step states, the scene draft,
the passages of a selection and the AI analysis range.

States and the scene are working DRAFTS saved very often, so only their shape,
schema version and size are checked, never their business consistency: a draft scene
may be incomplete, and is fully validated when the render starts (montage/validation.py)."""
import json
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import config
from ..montage import constants as montage_constants
from ..montage.errors import SceneIssue
from ..montage.pydantic_errors import issues_from_validation_error
from ..services.languages import LANGUAGE_CODE_PATTERN
from .constants import STATE_SCHEMA_VERSION
from .errors import ProjectValidationError

STATE_STEPS = ("source", "selection", "montage", "launch")  # "done" has no state
MAX_UI_DEPTH = 8
_ID = dict(min_length=1, max_length=64)
_END_TOLERANCE_SECONDS = 0.5  # a bound may overshoot the known duration by this much


# ── Per-step states ──────────────────────────────────────────────────────────

class _State(BaseModel):
  model_config = ConfigDict(extra="forbid")

  schema_version: int
  # Front-only state (open tab, zoom, collapsed panel...): free-form, but bounded in size and depth.
  ui: dict[str, Any] = Field(default_factory=dict)


class SourceState(_State):
  pass


class SelectionState(_State):
  active_source_id: Optional[str] = Field(None, **_ID)  # source shown in the selection editor


class MontageState(_State):
  preset_id: Optional[str] = Field(None, **_ID)  # chosen style preset
  publish_language: Optional[str] = Field(None, pattern=LANGUAGE_CODE_PATTERN)
  active_selection_id: Optional[str] = Field(None, **_ID)  # extract being edited (AI clips)


class LaunchState(_State):
  title: Optional[str] = Field(None, max_length=config.PROJECT_TITLE_MAX_LENGTH)
  publish_language: Optional[str] = Field(None, pattern=LANGUAGE_CODE_PATTERN)


_MODELS: dict[str, type[_State]] = {
  "source": SourceState,
  "selection": SelectionState,
  "montage": MontageState,
  "launch": LaunchState,
}


def _depth(value: Any, level: int = 0) -> int:
  if isinstance(value, dict):
    return max([_depth(v, level + 1) for v in value.values()] or [level + 1])
  if isinstance(value, list):
    return max([_depth(v, level + 1) for v in value] or [level + 1])
  return level


def _size(value: Any) -> int:
  return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def upgrade_state(step: str, state: dict) -> dict:
  """Bring a state written with an older schema up to the current version.

  Only schema v1 exists, so there is nothing to migrate yet; each future version
  adds its own transformation here (v1 -> v2, ...)."""
  return state


def validate_state(step: str, raw: Any) -> dict:
  """The normalized state to store, or a ProjectValidationError."""
  path = f"states.{step}"
  if step not in _MODELS:
    raise ProjectValidationError.single(path, f"Cette étape n'a pas d'état (attendu : {', '.join(STATE_STEPS)}).")
  if not isinstance(raw, dict):
    raise ProjectValidationError.single(path, "Objet attendu.")
  if raw.get("schema_version") != STATE_SCHEMA_VERSION:
    raise ProjectValidationError.single(
      f"{path}.schema_version", f"Version de schéma non prise en charge (attendu : {STATE_SCHEMA_VERSION}).")

  try:
    state = _MODELS[step].model_validate(raw)
  except ValidationError as e:
    raise ProjectValidationError([SceneIssue(f"{path}.{i.path}", i.message) for i in issues_from_validation_error(e)])

  normalized = state.model_dump(mode="json", exclude_none=True)
  if _depth(normalized["ui"]) > MAX_UI_DEPTH:
    raise ProjectValidationError.single(path + ".ui", f"Trop de niveaux d'imbrication (maximum {MAX_UI_DEPTH}).")
  if _size(normalized) > config.PROJECT_STATE_MAX_BYTES:
    raise ProjectValidationError.single(path, f"État trop volumineux (maximum {config.PROJECT_STATE_MAX_BYTES} octets).")
  return normalized


# ── Scene draft ──────────────────────────────────────────────────────────────

def validate_scene_draft(raw: Any, path: str = "scene") -> dict:
  """A scene draft: an object of the current scene version, with a bounded size."""
  if not isinstance(raw, dict):
    raise ProjectValidationError.single(path, "Objet attendu.")
  if raw.get("version") != montage_constants.SCENE_VERSION:
    raise ProjectValidationError.single(
      f"{path}.version", f"Version de scène non prise en charge (attendu : {montage_constants.SCENE_VERSION}).")
  if _size(raw) > config.PROJECT_SCENE_MAX_BYTES:
    raise ProjectValidationError.single(path, f"Scène trop volumineuse (maximum {config.PROJECT_SCENE_MAX_BYTES} octets).")
  return raw


# ── Passages and analysis range ──────────────────────────────────────────────

class Segment(BaseModel):
  model_config = ConfigDict(extra="forbid")

  start: float = Field(ge=0)
  end: float = Field(gt=0)


def _past_duration(end: float, duration_seconds: Optional[float]) -> bool:
  return bool(duration_seconds) and end > duration_seconds + _END_TOLERANCE_SECONDS


def validate_segments(raw: Any, duration_seconds: Optional[float], path: str = "segments") -> list[dict]:
  """The passages of a selection: 1 to PROJECT_MAX_SEGMENTS, `start < end`, sorted, without
  overlap, and inside the video when its duration is known."""
  if not isinstance(raw, list) or not raw:
    raise ProjectValidationError.single(path, "Au moins un passage attendu.")
  if len(raw) > config.PROJECT_MAX_SEGMENTS:
    raise ProjectValidationError.single(path, f"Au plus {config.PROJECT_MAX_SEGMENTS} passages autorisés.")

  issues: list[SceneIssue] = []
  segments: list[dict] = []
  for index, item in enumerate(raw):
    item_path = f"{path}[{index}]"
    try:
      segment = Segment.model_validate(item)
    except ValidationError as e:
      issues += [SceneIssue(f"{item_path}.{i.path}", i.message) for i in issues_from_validation_error(e)]
      continue

    if segment.start >= segment.end:
      issues.append(SceneIssue(item_path, "Le début doit précéder la fin."))
    elif _past_duration(segment.end, duration_seconds):
      issues.append(SceneIssue(f"{item_path}.end", f"La fin dépasse la durée de la vidéo ({duration_seconds:g} s)."))
    elif segments and segment.start < segments[-1]["end"]:
      issues.append(SceneIssue(item_path, "Les passages doivent être triés et ne pas se chevaucher."))
    else:
      segments.append({"start": round(segment.start, 3), "end": round(segment.end, 3)})

  if issues:
    raise ProjectValidationError(issues)
  return segments


def validate_analysis_range(start: Optional[float], end: Optional[float], duration_seconds: Optional[float],
                            path: str = "analysis_range") -> None:
  """The AI analysis range: consistent bounds, inside the known duration."""
  if (start is None) != (end is None):
    raise ProjectValidationError.single(path, "Début et fin vont ensemble.")
  if start is None:
    return
  if start < 0 or end <= start:
    raise ProjectValidationError.single(path, "Le début doit être positif et précéder la fin.")
  if _past_duration(end, duration_seconds):
    raise ProjectValidationError.single(f"{path}.end", f"La fin dépasse la durée de la vidéo ({duration_seconds:g} s).")
