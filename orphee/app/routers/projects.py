"""Projects: every front journey (download, montage, AI clips) is saved server-side and resumed
at the right step. Model, steps, invalidation rules and examples: orphee/docs/projects.md.

Access is owner-only (another account's project is a 404, admins included). "Deleting" a project
archives it: nothing is erased. Responses never carry AI costs or tokens."""
import uuid
from datetime import datetime
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import media_tokens
from ..auth import require_auth
from ..http_errors import http_error
from ..projects import service, store
from ..projects.constants import PROJECT_NOT_FOUND
from ..projects.schemas import (
  CreateProjectRequest, PatchProjectRequest, PatchSelectionRequest, ProjectStatus, ProjectStep, ProjectType,
  SelectionBody, SourceBody,
)
from ..projects.views import project_ack, project_detail, project_summary, selection_view, source_view
from ..services.clipper_errors import ClipperError
from ..storage.settings import load_policy
from ..videos import store as videos_store
from ..videos.views import video_item

router = APIRouter()

CONFIRM = Query(None, description="false: preview what would be lost, nothing is written; true: the user confirmed")


# ── Helpers ──────────────────────────────────────────────────────────────────

def _provided(body: BaseModel) -> dict[str, Any]:
  """Only the fields actually sent (an explicit `null` counts)."""
  return body.model_dump(exclude_unset=True)


async def _call(coroutine):
  """Await a service call, turning its business errors into HTTP responses."""
  try:
    return await coroutine
  except ClipperError as e:
    raise http_error(e)


async def _project(project_id: str, user: dict, allow_archived: bool = True) -> dict:
  return await _call(service.load_owned(project_id, user, allow_archived))


def _not_found(what: str) -> HTTPException:
  return http_error(ClipperError(PROJECT_NOT_FOUND, f"{what} introuvable."))


async def _confirmed(preview: dict, confirm: Optional[bool]) -> Optional[dict]:
  """The preview to return as is (`confirm=false`), or None to go on.

  Raises `409 PROJECT_CONFIRMATION_REQUIRED` when the change makes the user lose something and
  they have not confirmed (`confirm` missing)."""
  if confirm is False:
    return {"dry_run": True, **preview}
  if preview["requires_confirmation"] and confirm is not True:
    raise http_error(service.ConfirmationRequired(preview))
  return None


# ── Projects ─────────────────────────────────────────────────────────────────

async def _detail(project_id: str, user: dict, include_scenes: bool = True) -> dict:
  project = await _project(str(project_id), user)
  project_id = str(project["id"])
  policy = await load_policy()
  signer = media_tokens.MediaSigner.create(user, policy.media_url_ttl_hours)

  sources = await store.list_sources(project_id)
  selections = await store.list_selections(project_id)
  linked = await store.list_linked(project_id)
  videos, _ = await videos_store.list_videos(
    str(user["id"]), {"project_id": project_id}, "created_at", True, 100, 0, policy)
  return project_detail(project, sources, selections, linked, [video_item(v, signer, user) for v in videos], signer, include_scenes)


@router.post("", status_code=201)
async def create_project(body: CreateProjectRequest, user: dict = Depends(require_auth)):
  """Create a project at the `source` step, named automatically; `source` adds the first source in the same request."""
  source = body.source.model_dump(exclude_unset=True) if body.source is not None else None
  project = await _call(service.create(user, body.type, body.title, body.states, body.scene, source))
  return await _detail(project["id"], user)


@router.get("")
async def list_projects(
  type: Optional[ProjectType] = Query(None),
  status: Optional[ProjectStatus] = Query(None, description="Missing: everything but archived"),
  step: Optional[ProjectStep] = Query(None),
  q: Optional[str] = Query(None, max_length=100, description="Search in the title"),
  created_after: Optional[datetime] = Query(None),
  created_before: Optional[datetime] = Query(None),
  updated_after: Optional[datetime] = Query(None),
  updated_before: Optional[datetime] = Query(None),
  order: Literal["-updated_at", "updated_at", "-created_at", "created_at", "title", "-title"] = Query("-updated_at"),
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  include_empty: bool = Query(False, description="true: also the projects without any source (hidden by default)"),
  user: dict = Depends(require_auth),
):
  """My projects (summaries, no states or scenes), filterable by type, status, step and dates.
  Thumbnails are signed URLs valid until `media_expires_at`."""
  filters = {"type": type, "status": status, "step": step, "q": q, "created_after": created_after,
             "created_before": created_before, "updated_after": updated_after, "updated_before": updated_before,
             "include_empty": include_empty}
  rows, total = await store.list_projects(str(user["id"]), filters, order, limit, offset)
  signer = await media_tokens.signer_for(user)
  return {"total": total, "items": [project_summary(r, signer) for r in rows], "media_expires_at": signer.expires_at}


@router.get("/recent")
async def recent_unfinished_projects(
  limit: int = Query(5, ge=1, le=20),
  include_empty: bool = Query(False, description="true: also the projects without any source (hidden by default)"),
  user: dict = Depends(require_auth),
):
  """My unfinished projects, most recently edited first ("resume where I left off")."""
  rows, _ = await store.list_projects(
    str(user["id"]), {"status": "active", "include_empty": include_empty}, "-updated_at", limit, 0)
  signer = await media_tokens.signer_for(user)
  return {"items": [project_summary(r, signer) for r in rows], "media_expires_at": signer.expires_at}


@router.get("/{project_id}")
async def get_project(project_id: str, scenes: bool = Query(True, description="false: without scenes (lighter)"),
                      user: dict = Depends(require_auth)):
  """The whole project, to resume it: step states, scene draft, sources, selections (with each
  extract's montage), and the attached tasks and videos."""
  return await _detail(project_id, user, scenes)


@router.patch("/{project_id}")
async def patch_project(project_id: str, body: PatchProjectRequest,
                        full: bool = Query(False, description="true: return the full project"),
                        user: dict = Depends(require_auth)):
  """Partial save, meant to be called very often: only what is sent changes, and an identical
  save writes nothing (`changed: false`) so it can be replayed safely.

  The answer is light: `{id, step, furthest_step, status, title, revision, updated_at, changed}`.
  `revision` (optional) gives `409 PROJECT_REVISION_CONFLICT` if the project changed elsewhere meanwhile."""
  project = await _project(project_id, user)
  changes = _provided(body)
  expected_revision = changes.pop("revision", None)
  row, changed = await _call(service.patch(str(project["id"]), changes, expected_revision))
  return await _detail(project_id, user) if full else project_ack(row, changed)


@router.delete("/{project_id}")
async def archive_project(project_id: str, user: dict = Depends(require_auth)):
  """Archive the project (nothing is erased, neither its tasks nor its videos); `POST /projects/{id}/restore`
  reopens it. Running tasks carry on."""
  project = await _project(project_id, user)
  return project_ack(await service.archive(project), True)


@router.post("/{project_id}/restore")
async def restore_project(project_id: str, user: dict = Depends(require_auth)):
  project = await _project(project_id, user)
  return project_ack(await _call(service.restore(project)), True)


# ── Sources ──────────────────────────────────────────────────────────────────

async def _source(project: dict, source_id: str) -> dict:
  try:
    uuid.UUID(source_id)
  except ValueError:
    raise _not_found("Source")
  source = await store.get_source(str(project["id"]), source_id)
  if source is None or source["removed_at"] is not None:
    raise _not_found("Source")
  return source


@router.post("/{project_id}/sources", status_code=201)
async def add_source(project_id: str, body: SourceBody, user: dict = Depends(require_auth)):
  """Add a source. Idempotent: a URL already in the project is returned as is (`created: false`)."""
  project = await _project(project_id, user, allow_archived=False)
  source, created = await _call(service.add_source(project, _provided(body)))
  return source_view(source) | {"created": created}


@router.patch("/{project_id}/sources/{source_id}")
async def update_source(project_id: str, source_id: str, body: SourceBody, confirm: Optional[bool] = CONFIRM,
                        user: dict = Depends(require_auth)):
  """Change a source. A new `url` sets this source's selections aside (style settings are kept);
  a new `analysis_range` marks the analysis "to redo" (`analysis.stale`). No running task is cancelled.

  When the change makes the user lose something, `?confirm=false` returns what would be lost
  (`requires_confirmation`, `impacts`, `kept`, a ready-to-show `confirmation_message`) without writing,
  and without `?confirm=true` the request is refused (`409 PROJECT_CONFIRMATION_REQUIRED`)."""
  project = await _project(project_id, user, allow_archived=False)
  source = await _source(project, source_id)
  data = _provided(body)

  preview = await _call(service.source_update_impacts(project, source, data))
  if (early := await _confirmed(preview, confirm)) is not None:
    return early

  updated, changed = await _call(service.update_source(project, source, data))
  return source_view(updated) | {"changed": changed}


@router.delete("/{project_id}/sources/{source_id}")
async def remove_source(project_id: str, source_id: str, confirm: Optional[bool] = CONFIRM, user: dict = Depends(require_auth)):
  """Remove the source from the project (marked, never deleted); its selections are set aside.
  Same confirmation as `PATCH` (`?confirm=false` previews, `?confirm=true` applies)."""
  project = await _project(project_id, user, allow_archived=False)
  source = await _source(project, source_id)

  preview = await service.source_remove_impacts(project, source)
  if (early := await _confirmed(preview, confirm)) is not None:
    return early
  return source_view(await service.remove_source(project, source))


# ── Selections ───────────────────────────────────────────────────────────────

async def _selection(project: dict, selection_id: str) -> dict:
  try:
    uuid.UUID(selection_id)
  except ValueError:
    raise _not_found("Sélection")
  selection = await store.get_selection(str(project["id"]), selection_id)
  if selection is None or selection["discarded_at"] is not None:
    raise _not_found("Sélection")
  return selection


@router.post("/{project_id}/selections", status_code=201)
async def add_selection(project_id: str, body: SelectionBody, user: dict = Depends(require_auth)):
  """Add a manual range (`kind` = range, `segments` required) or a kept AI moment (`kind` = moment,
  `moment_id`; `segments` optional and defaulting to the proposed bounds).

  The proposed moment is never modified: the adjusted bounds live in the selection."""
  project = await _project(project_id, user, allow_archived=False)
  created = await _call(service.add_selection(project, user, _provided(body)))
  selection = await store.get_selection(str(project["id"]), str(created["id"]))
  return selection_view(selection, await media_tokens.signer_for(user))


@router.patch("/{project_id}/selections/{selection_id}")
async def update_selection(project_id: str, selection_id: str, body: PatchSelectionRequest, user: dict = Depends(require_auth)):
  """Passages, label, order or the extract's montage. Changing the passages keeps the montage.
  Idempotent (`changed`)."""
  project = await _project(project_id, user, allow_archived=False)
  selection = await _selection(project, selection_id)

  _, changed = await _call(service.update_selection(project, selection, _provided(body)))
  fresh = await store.get_selection(str(project["id"]), selection_id)
  return selection_view(fresh, await media_tokens.signer_for(user), include_scene=False) | {"changed": changed}


@router.delete("/{project_id}/selections/{selection_id}")
async def discard_selection(project_id: str, selection_id: str, user: dict = Depends(require_auth)):
  """Set the selection aside (marked, never deleted)."""
  project = await _project(project_id, user, allow_archived=False)
  selection = await _selection(project, selection_id)

  await service.discard_selection(project, selection)
  fresh = await store.get_selection(str(project["id"]), selection_id)
  return selection_view(fresh, await media_tokens.signer_for(user), include_scene=False)
