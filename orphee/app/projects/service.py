"""Project business rules (see orphee/docs/projects.md).

This module owns the project lifecycle: create, save (PATCH), archive, restore and access
checks. Sources and selections have their own modules, re-exported below so callers keep
using `projects.service` as the single entry point.

What happens when a project changes:
- changing a source's URL sets aside that source's selections (marked, never deleted) while the
  montage style is kept; changing the analysis range of an already analysed source marks the
  analysis "to redo" (the old one stays in the clipper history);
- changing a selection's passages keeps the extract's montage;
- anything that would make the user lose something asks for a CONFIRMATION first (sources.py,
  impacts.py);
- going back to a step already reached loses nothing (`furthest_step` remembers the furthest);
- a task already launched is NEVER cancelled by editing the project: this package never touches the queue.

A save that changes nothing writes nothing (no revision, no modification date), so the
front's auto-save is idempotent."""
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from .. import config, pg
from ..services.clipper_errors import ClipperError
from . import states, store
from .constants import (
  ACTIVE, ARCHIVED, DEFAULT_TITLES, DONE, PROJECT_ARCHIVED, PROJECT_LIMIT_REACHED, PROJECT_NOT_FOUND,
  PROJECT_REVISION_CONFLICT, STEP_DONE, STEPS, TYPE_TRANSITIONS, TYPES,
)
from .errors import ProjectValidationError
from .selections import add_selection, discard_selection, update_selection  # noqa: F401 (re-exported)
from .sources import (  # noqa: F401 (re-exported)
  ConfirmationRequired, add_source, attach_analysis, new_source_fields, remove_source, source_remove_impacts,
  source_update_impacts, update_source,
)

_UNSET: Any = object()
_ARCHIVED_ACTION = "Restaure-le (POST /projects/{id}/restore) pour le modifier."


class RevisionConflict(ClipperError):
  def __init__(self, current_revision: int):
    super().__init__(
      PROJECT_REVISION_CONFLICT, "Ce projet a été modifié ailleurs depuis ta dernière sauvegarde.",
      action="Recharge le projet (GET /projects/{id}) puis refais ta modification.")
    self.current_revision = current_revision

  def to_dict(self) -> dict:
    return {**super().to_dict(), "revision": self.current_revision}


# ── Names ────────────────────────────────────────────────────────────────────

def _clean_title(title: Optional[str]) -> Optional[str]:
  title = (title or "").strip()
  if len(title) > config.PROJECT_TITLE_MAX_LENGTH:
    raise ProjectValidationError.single("title", f"Titre trop long (maximum {config.PROJECT_TITLE_MAX_LENGTH} caractères).")
  return title or None


def auto_title(type_: str, source_title: Optional[str]) -> str:
  """The name of a new project: its first source's title (shortened if needed), or the type's
  default ("Nouveau montage"...) when there is no source."""
  title = (source_title or "").strip()
  if not title:
    return DEFAULT_TITLES[type_]
  limit = config.PROJECT_TITLE_MAX_LENGTH
  return title if len(title) <= limit else title[: limit - 1].rstrip() + "…"


# ── Access ───────────────────────────────────────────────────────────────────

async def load_owned(project_id: str, user: dict, allow_archived: bool = True) -> dict:
  """The user's project; anything else is a 404 so another account's project is never revealed."""
  try:
    uuid.UUID(str(project_id))
  except ValueError:
    raise ClipperError(PROJECT_NOT_FOUND, "Projet introuvable.")

  project = await store.get_project(str(project_id))
  if project is None or str(project["user_id"]) != str(user["id"]):
    raise ClipperError(PROJECT_NOT_FOUND, "Projet introuvable.")
  if not allow_archived and project["status"] == ARCHIVED:
    raise ClipperError(PROJECT_ARCHIVED, "Ce projet est archivé.", action=_ARCHIVED_ACTION)
  return project


async def resolve_launch_project(user: dict, project_id: Optional[str]) -> Optional[dict]:
  """For launch endpoints (optional `project_id`): None when the launch is not tied to a project,
  else the checked project (the user's, not archived). Call it BEFORE any write (credit, row, task)."""
  if project_id is None:
    return None
  return await load_owned(project_id, user, allow_archived=False)


# ── Create ───────────────────────────────────────────────────────────────────

async def create(user: dict, type_: str, title: Optional[str], states_in: Optional[dict], scene: Optional[dict],
                 source: Optional[dict] = None) -> dict:
  """A new project at the `source` step, optionally with its first source.

  Everything is validated before the first write."""
  if type_ not in TYPES:
    raise ProjectValidationError.single("type", f"Type inconnu (attendu : {', '.join(TYPES)}).")
  if await store.count_open_projects(str(user["id"])) >= config.PROJECT_MAX_PER_USER:
    raise ClipperError(
      PROJECT_LIMIT_REACHED, f"Tu as atteint la limite de {config.PROJECT_MAX_PER_USER} projets.",
      action="Archive ou termine d'anciens projets.")

  validated_states = {step: states.validate_state(step, raw) for step, raw in (states_in or {}).items()}
  source_fields = new_source_fields(source) if source is not None else None
  name = _clean_title(title) or auto_title(type_, (source or {}).get("title"))
  draft = states.validate_scene_draft(scene) if scene is not None else None

  project = await store.create_project(str(user["id"]), type_, name, validated_states, draft)
  if source_fields is not None:
    await store.add_source(str(project["id"]), source_fields)
  return project


# ── Save (PATCH) ─────────────────────────────────────────────────────────────

def _status_for(step: str, status: str) -> str:
  if step == STEP_DONE:
    return DONE
  return ACTIVE if status == DONE else status


def _validate_changes(changes: dict) -> tuple[dict, dict, Any]:
  """Validate what a save sends, before anything is locked. Returns (plain values, new states, scene)."""
  values: dict[str, Any] = {}

  if "title" in changes:
    values["title"] = _clean_title(changes["title"])
    if values["title"] is None:
      raise ProjectValidationError.single("title", "Le nom du projet ne peut pas être vide.")
  if "type" in changes:
    if changes["type"] not in TYPES:
      raise ProjectValidationError.single("type", f"Type inconnu (attendu : {', '.join(TYPES)}).")
    values["type"] = changes["type"]
  if "step" in changes:
    if changes["step"] not in STEPS:
      raise ProjectValidationError.single("step", f"Étape inconnue (attendu : {', '.join(STEPS)}).")
    values["step"] = changes["step"]

  new_states = {step: None if raw is None else states.validate_state(step, raw) for step, raw in (changes.get("states") or {}).items()}
  for step in new_states:
    if step not in states.STATE_STEPS:
      raise ProjectValidationError.single(f"states.{step}", f"Cette étape n'a pas d'état (attendu : {', '.join(states.STATE_STEPS)}).")

  scene = _UNSET
  if "scene" in changes:
    scene = None if changes["scene"] is None else states.validate_scene_draft(changes["scene"])
  return values, new_states, scene


def _merge_states(current: Optional[dict], new_states: dict) -> dict:
  """Each sent state replaces the stored one for its step; `None` erases it."""
  merged = dict(current or {})
  for step, state in new_states.items():
    if state is None:
      merged.pop(step, None)
    else:
      merged[step] = state
  return merged


def _check_type_change(current_type: str, new_type: str) -> None:
  if new_type != current_type and new_type not in TYPE_TRANSITIONS[current_type]:
    allowed = ", ".join(sorted(TYPE_TRANSITIONS[current_type])) or "aucun"
    raise ProjectValidationError.single(
      "type", f"Un projet « {current_type} » ne peut pas devenir « {new_type} » (changements permis : {allowed}).")


async def patch(project_id: str, changes: dict, expected_revision: Optional[int]) -> tuple[dict, bool]:
  """Apply a partial save. `changes` only holds what was sent: title, type, step,
  states ({step: state | None}) and scene. Returns (project, changed?).

  Nothing is written when nothing changes, so a save replayed after a lost answer never conflicts."""
  values, new_states, scene = _validate_changes(changes)  # validation first: nothing is locked for an invalid request

  async with pg.transaction() as conn:
    current = await store.lock_project(conn, project_id)
    if current is None:
      raise ClipperError(PROJECT_NOT_FOUND, "Projet introuvable.")
    if current["status"] == ARCHIVED:
      raise ClipperError(PROJECT_ARCHIVED, "Ce projet est archivé.", action=_ARCHIVED_ACTION)

    if new_states:
      values["states"] = _merge_states(current["states"], new_states)
    if scene is not _UNSET:
      values["scene"] = scene
    if "type" in values:
      _check_type_change(current["type"], values["type"])

    step = values.get("step", current["step"])
    if step != current["step"]:
      values["status"] = _status_for(step, current["status"])
    reached = current.get("furthest_step") or current["step"]
    if STEPS.index(step) > STEPS.index(reached):
      values["furthest_step"] = step  # going back never lowers it

    delta = {key: value for key, value in values.items() if value != current.get(key)}
    if not delta:
      return current, False
    if expected_revision is not None and expected_revision != current["revision"]:
      raise RevisionConflict(current["revision"])
    return await store.write_project(conn, project_id, delta), True


# ── Archive and restore ──────────────────────────────────────────────────────

async def archive(project: dict) -> dict:
  """"Deleting" a project archives it: nothing is erased, neither its tasks nor its videos."""
  if project["status"] == ARCHIVED:
    return project

  async with pg.transaction() as conn:
    await store.lock_project(conn, str(project["id"]))
    return await store.write_project(conn, str(project["id"]), {"status": ARCHIVED, "archived_at": datetime.now(timezone.utc)})


async def restore(project: dict) -> dict:
  if project["status"] != ARCHIVED:
    return project
  if await store.count_open_projects(str(project["user_id"])) >= config.PROJECT_MAX_PER_USER:
    raise ClipperError(
      PROJECT_LIMIT_REACHED, f"Tu as atteint la limite de {config.PROJECT_MAX_PER_USER} projets.",
      action="Archive ou termine d'anciens projets.")

  async with pg.transaction() as conn:
    await store.lock_project(conn, str(project["id"]))
    return await store.write_project(
      conn, str(project["id"]), {"status": DONE if project["step"] == STEP_DONE else ACTIVE, "archived_at": None})


# ── A project around a kept analysis ─────────────────────────────────────────

async def project_for_analysis(user: dict, source: dict) -> tuple[str, bool]:
  """(project id, created?) for a finished analysis without a project: no new analysis, no credit.
  Idempotent, simultaneous calls included (one lock per analysis)."""
  source_id, user_id = str(source["id"]), str(user["id"])
  async with pg.transaction() as lock:
    await lock.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"analysis-project:{source_id}",))
    existing = await pg.fetch_one(
      "SELECT p.id FROM orphee_projects p WHERE p.user_id = %(user)s AND p.status <> 'archived' AND ("
      "  p.id = (SELECT project_id FROM orphee_clipper_sources WHERE id = %(source)s)"
      "  OR EXISTS (SELECT 1 FROM orphee_project_sources ps WHERE ps.project_id = p.id AND ps.removed_at IS NULL"
      "             AND ps.analysis_source_id = %(source)s)) "
      "ORDER BY p.updated_at DESC LIMIT 1", {"user": user_id, "source": source_id})
    if existing is not None:
      return str(existing["id"]), False
    project = await create(user, "clips_ai", (source.get("title") or "")[:config.PROJECT_TITLE_MAX_LENGTH] or None, None, None)
    await attach_analysis(
      project, source,
      float(source["requested_start_seconds"]) if source.get("requested_start_seconds") is not None else None,
      float(source["requested_end_seconds"]) if source.get("requested_end_seconds") is not None else None)
    await pg.fetch_one("UPDATE orphee_projects SET step = 'selection', furthest_step = 'selection' WHERE id = %s RETURNING id",
                       (str(project["id"]),))
    await pg.fetch_one("UPDATE orphee_clipper_sources SET project_id = %s WHERE id = %s RETURNING id",
                       (str(project["id"]), source_id))
  return str(project["id"]), True
