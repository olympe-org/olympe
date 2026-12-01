"""Rules for a project's sources: adding, changing, removing, and what each costs the user.

Changing or removing a source can make the user lose something (passages, the link to an
analysis). The `*_impacts` functions describe that without writing anything, so the router can
ask for confirmation first (projects/impacts.py words it)."""
from datetime import datetime, timezone
from typing import Any, Optional

from .. import config, credit_costs, pg
from ..services.clipper_errors import ClipperError
from ..services.platform import detect_platform, normalize_url
from . import impacts, states, store
from .changes import differs, same_number
from .constants import DISCARD_SOURCE_CHANGED, DISCARD_SOURCE_REMOVED, PROJECT_CONFIRMATION_REQUIRED, PROJECT_LIMIT_REACHED
from .errors import ProjectValidationError


class ConfirmationRequired(ClipperError):
  """The change makes the user lose something: the front must confirm with them
  (`confirmation_message` is ready to display), then repeat the request with `?confirm=true`."""

  def __init__(self, preview: dict):
    super().__init__(
      PROJECT_CONFIRMATION_REQUIRED, preview["confirmation_message"],
      action="Demande confirmation à l'utilisateur, puis renvoie la requête avec ?confirm=true.")
    self.preview = preview

  def to_dict(self) -> dict:
    return {**super().to_dict(), "impacts": self.preview["impacts"], "kept": self.preview["kept"]}


# ── Reading what the user typed ──────────────────────────────────────────────

def _source_fields(data: dict) -> dict:
  """Source columns from user input: the URL normalized and its platform deduced."""
  fields: dict[str, Any] = {}
  if data.get("url") is not None:
    url = normalize_url(data["url"])
    fields.update(url=url, platform=detect_platform(url))
  for key in ("title", "channel_name", "duration_seconds", "thumbnail_url"):
    if key in data:
      fields[key] = data[key]
  return fields


def _range_fields(data: dict, duration: Optional[float]) -> dict:
  """The analysis range sent (`analysis_range`: {start, end}, or null for the whole video)."""
  if "analysis_range" not in data:
    return {}
  value = data["analysis_range"]
  start, end = (value["start"], value["end"]) if value else (None, None)
  states.validate_analysis_range(start, end, duration)
  return {"analysis_start_seconds": start, "analysis_end_seconds": end}


def new_source_fields(data: dict) -> dict:
  """Validated columns of a NEW source: the URL is required and the range must fit the duration."""
  if not data.get("url"):
    raise ProjectValidationError.single("url", "Champ obligatoire.")
  fields = _source_fields(data)
  fields.update(_range_fields(data, fields.get("duration_seconds")))
  return fields


# ── Adding ───────────────────────────────────────────────────────────────────

async def add_source(project: dict, data: dict) -> tuple[dict, bool]:
  """Add a source. A URL already in the project returns the existing one (idempotent, so the
  front's auto-save can safely replay the call). Returns (source, created?)."""
  project_id = str(project["id"])
  fields = new_source_fields(data)

  existing = await store.find_source_by_url(project_id, fields["url"])
  if existing is not None:
    return existing, False
  if await store.count_active_sources(project_id) >= config.PROJECT_MAX_SOURCES:
    raise ClipperError(
      PROJECT_LIMIT_REACHED, f"Un projet contient au plus {config.PROJECT_MAX_SOURCES} sources.", action="Retire une source.")

  source = await store.add_source(project_id, fields)
  await store.touch_project(project_id)
  return source, True


async def attach_analysis(project: dict, clipper_source: dict, start: Optional[float], end: Optional[float]) -> None:
  """An analysis was just launched from this project: it becomes the current analysis of the
  matching source (created from what the launch knows if needed).

  The source limit is not enforced again here: the launch already happened."""
  project_id = str(project["id"])
  source = await store.find_source_by_url(project_id, clipper_source["url"])
  if source is None:
    source = await store.add_source(project_id, {
      "url": clipper_source["url"], "platform": clipper_source["platform"], "title": clipper_source.get("title"),
      "channel_name": clipper_source.get("channel_name"), "duration_seconds": clipper_source.get("duration_seconds"),
      "thumbnail_url": clipper_source.get("thumbnail_url"),
    })
  await store.set_analysis(project_id, str(source["id"]), str(clipper_source["id"]), start, end)
  await store.touch_project(project_id)


# ── Changing ─────────────────────────────────────────────────────────────────

async def _prepare_update(project_id: str, source: dict, data: dict) -> tuple[dict, bool, bool]:
  """(fields to write, source replaced?, analysis range changed?). Validates only, writes nothing,
  so both the consequences preview and the update itself use it."""
  fields = _source_fields(data)
  new_duration = fields.get("duration_seconds", source["duration_seconds"])

  replaced = "url" in fields and fields["url"] != source["url"]
  if replaced:
    duplicate = await store.find_source_by_url(project_id, fields["url"])
    if duplicate is not None and str(duplicate["id"]) != str(source["id"]):
      raise ProjectValidationError.single("url", "Cette vidéo est déjà une source du projet.")

  fields.update(_range_fields(data, new_duration))
  range_changed = not replaced and "analysis_start_seconds" in fields and not (
    same_number(fields["analysis_start_seconds"], source["analysis_start_seconds"])
    and same_number(fields["analysis_end_seconds"], source["analysis_end_seconds"]))
  return fields, replaced, range_changed


async def _reanalysis_credits(source: dict, fields: Optional[dict] = None, replaced: bool = False) -> Optional[int]:
  """What analysing the source again would cost, with the changes in `fields` applied; None when the range
  or the duration is not known yet (a replaced video has neither until it is read)."""
  if replaced:
    return None
  merged = {**{k: source[k] for k in ("analysis_start_seconds", "analysis_end_seconds", "duration_seconds")},
            **(fields or {})}
  seconds = credit_costs.analysis_seconds(
    merged["analysis_start_seconds"], merged["analysis_end_seconds"], merged["duration_seconds"])
  return credit_costs.analysis_credits(seconds, await credit_costs.cost_of("analysis")) if seconds else None


def _has_montage_style(project: dict, selections: dict) -> bool:
  return bool((project.get("states") or {}).get("montage") or project.get("scene") is not None or selections["with_scene"])


async def source_update_impacts(project: dict, source: dict, data: dict) -> dict:
  """What `update_source(data)` would make the user lose (see impacts.py); writes nothing.

  Validates `data` exactly like the update does, so it raises the same 422s."""
  fields, replaced, range_changed = await _prepare_update(str(project["id"]), source, data)
  if not (replaced or range_changed):
    return impacts.build(impacts.RANGE, 0, False, None, False)

  selections = await store.count_source_selections(str(source["id"]))
  return impacts.build(
    impacts.REPLACE if replaced else impacts.RANGE, selections["total"], source["analysis_source_id"] is not None,
    await _reanalysis_credits(source, fields, replaced), _has_montage_style(project, selections))


async def update_source(project: dict, source: dict, data: dict) -> tuple[dict, bool]:
  """Change a source and apply the invalidation rules. The confirmation is asked by the caller
  before it gets here. Returns (source, changed?)."""
  project_id = str(project["id"])
  fields, replaced, range_changed = await _prepare_update(project_id, source, data)

  async with pg.transaction() as conn:
    await store.lock_project(conn, project_id)

    if replaced:
      # Another video: the old analysis, range and selections no longer apply to it.
      history = [*(source["url_history"] or []), {"url": source["url"], "replaced_at": datetime.now(timezone.utc).isoformat()}]
      fields = {
        "title": None, "channel_name": None, "duration_seconds": None, "thumbnail_url": None,
        "analysis_start_seconds": None, "analysis_end_seconds": None, **fields,
        "analysis_source_id": None, "analysis_stale": False, "url_history": history,
      }
    elif range_changed and source["analysis_source_id"] is not None:
      fields["analysis_stale"] = True  # the existing analysis no longer matches: it must be redone

    delta = {k: v for k, v in fields.items() if k not in source or differs(v, source[k])}
    if not delta:
      return source, False

    updated = await store.update_source(conn, str(source["id"]), delta)
    if replaced:
      await store.discard_source_selections(conn, str(source["id"]), DISCARD_SOURCE_CHANGED)
    await store.touch_project(project_id, conn)
    return updated, True


# ── Removing ─────────────────────────────────────────────────────────────────

async def source_remove_impacts(project: dict, source: dict) -> dict:
  selections = await store.count_source_selections(str(source["id"]))
  return impacts.build(
    impacts.REMOVE, selections["total"], source["analysis_source_id"] is not None,
    await _reanalysis_credits(source), _has_montage_style(project, selections))


async def remove_source(project: dict, source: dict) -> dict:
  """Remove a source from the project: marked, never deleted; its selections are set aside."""
  if source["removed_at"] is not None:
    return source

  async with pg.transaction() as conn:
    await store.lock_project(conn, str(project["id"]))
    removed = await store.update_source(conn, str(source["id"]), {"removed_at": datetime.now(timezone.utc)})
    await store.discard_source_selections(conn, str(source["id"]), DISCARD_SOURCE_REMOVED)
    await store.touch_project(str(project["id"]), conn)
    return removed
