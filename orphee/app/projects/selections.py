"""Rules for a project's selections: manual ranges and AI moments the user kept.

A selection's `segments` hold the bounds ADJUSTED by the user; the moment Gemini proposed
(orphee_clipper_moments) is never modified."""
from datetime import datetime, timezone
from typing import Any

from .. import config, pg
from ..services.clipper_errors import ClipperError
from . import states, store
from .changes import differs
from .constants import DISCARD_USER, KIND_MOMENT, PROJECT_LIMIT_REACHED, PROJECT_NOT_FOUND, SELECTION_KINDS
from .errors import ProjectValidationError

LABEL_MAX_LENGTH = 200


def _clean_label(label: str | None) -> str | None:
  return (label or "").strip()[:LABEL_MAX_LENGTH] or None


async def _moment_for_project(moment_id: str, project_id: str, source: dict, user: dict) -> dict:
  """The user's moment, checked to come from an analysis of THIS source in THIS project."""
  from ..montage.moments import load_owned_moment  # late import: montage depends on projects for project_id

  try:
    moment = await load_owned_moment(moment_id, user)
  except ClipperError:  # missing, malformed or someone else's: same answer
    raise ProjectValidationError.single("moment_id", "Moment introuvable.")

  analysis = await pg.fetch_one("SELECT project_id, url FROM orphee_clipper_sources WHERE id = %s", (str(moment["source_id"]),))
  if analysis is None or str(analysis["project_id"] or "") != project_id or analysis["url"] != source["url"]:
    raise ProjectValidationError.single("moment_id", "Ce moment n'appartient pas à une analyse de cette source dans ce projet.")
  return moment


async def add_selection(project: dict, user: dict, data: dict) -> dict:
  project_id = str(project["id"])
  if data["kind"] not in SELECTION_KINDS:
    raise ProjectValidationError.single("kind", f"Type inconnu (attendu : {', '.join(SELECTION_KINDS)}).")

  source = await store.get_source(project_id, str(data["source_id"]))
  if source is None or source["removed_at"] is not None:
    raise ProjectValidationError.single("source_id", "Source inconnue dans ce projet.")
  if await store.count_active_selections(project_id) >= config.PROJECT_MAX_SELECTIONS:
    raise ClipperError(
      PROJECT_LIMIT_REACHED, f"Un projet contient au plus {config.PROJECT_MAX_SELECTIONS} sélections.", action="Retire une sélection.")

  moment_id, raw_segments = None, data.get("segments")
  if data["kind"] == KIND_MOMENT:
    if not data.get("moment_id"):
      raise ProjectValidationError.single("moment_id", "Champ obligatoire pour une sélection de moment.")
    moment = await _moment_for_project(str(data["moment_id"]), project_id, source, user)
    moment_id = str(moment["id"])
    if raw_segments is None:  # default to the bounds the AI proposed
      raw_segments = [{"start": float(s["start"]), "end": float(s["end"])} for s in (moment.get("segments") or [])]
  elif data.get("moment_id"):
    raise ProjectValidationError.single("moment_id", "Réservé aux sélections de type moment.")

  segments = states.validate_segments(raw_segments, source["duration_seconds"])
  scene = states.validate_scene_draft(data["scene"], "scene") if data.get("scene") is not None else None
  selection = await store.add_selection(
    project_id, str(source["id"]), data["kind"], moment_id, _clean_label(data.get("label")), segments, scene)
  await store.touch_project(project_id)
  return selection


async def update_selection(project: dict, selection: dict, data: dict) -> tuple[dict, bool]:
  """Change passages, label, order or the extract's montage. Changing the passages keeps the montage."""
  if selection["discarded_at"] is not None:
    raise ClipperError(PROJECT_NOT_FOUND, "Sélection introuvable.")

  fields: dict[str, Any] = {}
  if "segments" in data:
    source = await store.get_source(str(project["id"]), str(selection["project_source_id"]))
    fields["segments"] = states.validate_segments(data["segments"], source["duration_seconds"] if source else None)
  if "scene" in data:
    fields["scene"] = None if data["scene"] is None else states.validate_scene_draft(data["scene"])
  if "label" in data:
    fields["label"] = _clean_label(data["label"])
  if "position" in data:
    fields["position"] = data["position"]

  delta = {k: v for k, v in fields.items() if differs(v, selection[k])}
  if not delta:
    return selection, False

  updated = await store.update_selection(str(selection["id"]), delta)
  await store.touch_project(str(project["id"]))
  return updated, True


async def discard_selection(project: dict, selection: dict) -> dict:
  """Set a selection aside (marked, never deleted)."""
  if selection["discarded_at"] is not None:
    return selection
  updated = await store.update_selection(
    str(selection["id"]), {"discarded_at": datetime.now(timezone.utc), "discarded_reason": DISCARD_USER})
  await store.touch_project(str(project["id"]))
  return updated
