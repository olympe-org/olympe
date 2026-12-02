"""Montage: renders (launch, follow, cancel, relaunch), batches from the clipper, versioned scenes,
personal presets, remembered crops, and video files (playback, download, thumbnail, regeneration).

The "My videos" LIST, pinning and sharing are in routers/videos.py. Live tracking goes through
/tracking/render/{id}.

Access: the owner only (administrators included); another account's item is a 404. Responses never carry costs or tokens."""
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .. import media_tokens, montage_store, task_cancel, task_queue
from ..auth import require_auth
from ..db import get_db
from ..file_serving import serve_video
from ..media_access import authorize_file_request, missing_resource
from ..montage.errors import SCENE_INVALID, SceneValidationError
from ..montage.launch import ValidatedScene, assert_renders_enabled, enqueue_render, validate_for_launch
from ..montage.limits import load_limits
from ..montage.moments import load_owned_moment
from ..montage.presets import template_from_scene
from ..montage.validation import parse_scene
from ..montage.views import FILE_AVAILABLE, batch_view, render_view, scene_view, user_preset_view
from ..montage_task_handler import RELATED_ENTITY_TYPE
from ..projects.launch import launch_project
from ..services.clipper_errors import ClipperError
from ..storage import overage, quota, retention
from ..storage.settings import load_policy
from ..videos import regeneration, store as videos_store
from ..videos.constants import (
  FILE_DELETION_FAILED, KIND_RENDER, VIDEO_FILE_ALREADY_REMOVED, VIDEO_FILE_PRESENT, VIDEO_NOT_FINISHED,
)
from ..http_errors import api_error
from .montage import raise_montage_error

router = APIRouter()

THUMBNAIL_MEDIA_TYPE = "image/jpeg"
ACTIVE_TASK_STATUSES = ("queued", "leased", "running")
MAX_BATCH_ITEMS = 50
NAME_MAX_LENGTH = 100
RENDER_NOT_ACTIVE = "RENDER_NOT_ACTIVE"
RENDER_IN_PROGRESS = "RENDER_IN_PROGRESS"


# ── Schemas ──────────────────────────────────────────────────────────────────

class RenderRequest(BaseModel):
  scene: dict
  title: Optional[str] = Field(None, max_length=NAME_MAX_LENGTH)
  project_id: Optional[str] = Field(None, description="The project the render starts from (optional)")


class RetryRequest(BaseModel):
  scene: Optional[dict] = None  # edited scene: new version; absent: identical relaunch


class BatchItem(BaseModel):
  moment_id: str
  scene: dict


class BatchRequest(BaseModel):
  source_id: str
  title: Optional[str] = Field(None, max_length=NAME_MAX_LENGTH)
  project_id: Optional[str] = Field(None, description="The project the batch starts from (optional)")
  items: list[BatchItem] = Field(min_length=1, max_length=MAX_BATCH_ITEMS)


class UserPresetRequest(BaseModel):
  name: str = Field(min_length=1, max_length=NAME_MAX_LENGTH)
  description: Optional[str] = Field(None, max_length=500)
  scene: dict


# ── Access ───────────────────────────────────────────────────────────────────

def _owned(row: Optional[dict], user: dict, label: str) -> dict:
  if row is None or str(row["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail=f"{label} introuvable.")
  return row


async def _owned_render(render_id: str, user: dict) -> dict:
  return _owned(await montage_store.get_render(render_id), user, "Rendu")


async def _launch_guard(user: Optional[dict] = None, count: int = 1) -> None:
  """Kill switch, then the daily render limit (all or nothing for a batch)."""
  try:
    await assert_renders_enabled()
    if user is not None:
      await quota.assert_within_daily_limit(user, count)
  except ClipperError as e:
    raise_montage_error(e)


async def _launch_project_id(user: dict, project_id: Optional[str]) -> Optional[str]:
  """A launch's checked `project_id` (the user's, not archived), BEFORE any write."""
  project = await launch_project(user, project_id)
  return str(project["id"]) if project else None


async def _validated(user: dict, payload: dict, source_id: Optional[str] = None) -> ValidatedScene:
  try:
    return await validate_for_launch(user, payload, await load_limits(), expected_source_id=source_id)
  except ClipperError as e:
    raise_montage_error(e)


# ── Renders ───────────────────────────────────────────────────────────────

@router.post("/renders", status_code=201)
async def create_render(body: RenderRequest, user: dict = Depends(require_auth)):
  """Renders a scene (a batch of one, one e-mail at the end)."""
  project_id = await _launch_project_id(user, body.project_id)
  await _launch_guard(user)
  validated = await _validated(user, body.scene)
  batch = await montage_store.create_batch(str(user["id"]), None, body.title, project_id)
  render = await enqueue_render(user, validated, str(batch["id"]), project_id=project_id)
  return render_view(render, user["is_admin"])


@router.get("/renders/{render_id}")
async def get_render(render_id: str, user: dict = Depends(require_auth)):
  render = await _owned_render(render_id, user)
  task = await task_queue.get_latest_task_for_entity(RELATED_ENTITY_TYPE, render_id) if user["is_admin"] else None
  view = render_view(render, user["is_admin"], task, signer=await media_tokens.signer_for(user))
  video = view.get("video")
  if video and video["can_regenerate"]:
    row = await videos_store.get_video(render_id, await load_policy())
    video["can_regenerate"] = row is None or not row.get("regenerated_id")
  return view


@router.post("/renders/{render_id}/cancel")
async def cancel_render(render_id: str, user: dict = Depends(require_auth)):
  render = await _owned_render(render_id, user)
  task = await task_queue.get_latest_task_for_entity(RELATED_ENTITY_TYPE, render_id)
  if render["status"] in montage_store.TERMINAL_STATUSES or task is None or task["status"] not in ACTIVE_TASK_STATUSES:
    raise api_error(409, RENDER_NOT_ACTIVE, "Ce rendu n'est pas en cours.", status=render["status"])
  await task_cancel.cancel(str(task["id"]))
  return {"id": render_id, "detail": "Annulation demandée."}


@router.post("/renders/{render_id}/retry", status_code=201)
async def retry_render(render_id: str, body: RetryRequest, user: dict = Depends(require_auth)):
  """Relaunches a finished render (failed, cancelled or done) as a NEW render row, keeping the former
  one. With `scene`: a new scene version in the same lineage; without: the same version."""
  previous = await _owned_render(render_id, user)
  if previous["status"] not in montage_store.TERMINAL_STATUSES:
    raise api_error(409, RENDER_IN_PROGRESS, "Ce rendu est encore en cours.", status=previous["status"],
                    action="Attends sa fin, ou annule-le.")
  return await _relaunch(previous, body.scene, user)


async def _relaunch(previous: dict, scene_override: Optional[dict], user: dict) -> dict:
  await _launch_guard(user)
  scene_row = await montage_store.get_scene(str(previous["scene_id"]))
  owner = {**user, "id": str(previous["user_id"])}
  batch_row = await montage_store.get_batch(str(previous["batch_id"]))
  validated = await _validated(owner, scene_override if scene_override is not None else scene_row["scene"],
                               str(batch_row["source_id"]) if batch_row.get("source_id") else None)
  project_id = str(previous["project_id"]) if previous.get("project_id") else None  # a relaunch stays in the original project
  async with _one_regeneration(previous, scene_override, owner["id"]):
    return await _enqueue_relaunch(previous, scene_override, user, owner, scene_row, batch_row, validated, project_id)


@asynccontextmanager
async def _one_regeneration(previous: dict, scene_override: Optional[dict], owner_id: str):
  """Guards a relaunch that will REPLACE a video of the Library (see videos/regeneration.py): the
  same scene, from a video whose file is gone or from a failed attempt to remake one."""
  render_id = str(previous["id"])
  replaces = scene_override is None and (
    previous["status"] != montage_store.DONE or (previous.get("file_state") or FILE_AVAILABLE) != FILE_AVAILABLE)
  if replaces and previous["status"] != montage_store.DONE:
    replaces = any(m["status"] == montage_store.DONE for m in await regeneration.family(KIND_RENDER, render_id, owner_id))
  if not replaces:
    yield
    return
  async with regeneration.exclusive(KIND_RENDER, render_id, owner_id):
    yield


async def _enqueue_relaunch(previous: dict, scene_override: Optional[dict], user: dict, owner: dict, scene_row: dict,
                            batch_row: dict, validated, project_id: Optional[str]) -> dict:
  render_id = str(previous["id"])
  batch = await montage_store.create_batch(owner["id"], batch_row.get("source_id"), batch_row.get("title"), project_id)
  render = await enqueue_render(
    owner, validated, str(batch["id"]), moment_id=previous.get("moment_id") and str(previous["moment_id"]),
    lineage_id=str(scene_row["lineage_id"]), previous_render_id=render_id,
    existing_scene_id=None if scene_override is not None else str(scene_row["id"]), project_id=project_id,
  )
  return render_view(render, user["is_admin"])


# ── Batch launch from the clipper ───────────────────────────────────────────

@router.post("/batches", status_code=201)
async def create_batch(body: BatchRequest, user: dict = Depends(require_auth)):
  """One render per chosen extract, each with its scene. The WHOLE batch is validated before anything
  starts (errors per extract); renders are then independent."""
  project_id = await _launch_project_id(user, body.project_id)
  await _launch_guard(user, len(body.items))      # daily limit: the whole batch or nothing
  limits = await load_limits()
  validated, item_errors = [], []
  for index, item in enumerate(body.items):
    try:
      moment = await load_owned_moment(item.moment_id, user)
      if str(moment["source_id"]) != body.source_id:
        raise ClipperError(SCENE_INVALID, "Ce contenu n'appartient pas à cette analyse.")
      validated.append(await validate_for_launch(user, item.scene, limits, expected_source_id=body.source_id))
    except SceneValidationError as e:
      item_errors.append({"index": index, "moment_id": item.moment_id, "errors": [i.to_dict() for i in e.issues]})
    except ClipperError as e:
      if e.code in ("PROVIDER_BILLING_EXHAUSTED", "BUDGET_CAP_REACHED"):
        raise_montage_error(e)
      item_errors.append({"index": index, "moment_id": item.moment_id, "errors": [{"path": "moment_id", "message": e.message}]})
  if item_errors:
    raise HTTPException(status_code=422, detail={
      "code": SCENE_INVALID, "message": f"{len(item_errors)} extrait(s) invalide(s) : rien n'a été lancé.",
      "action": "Corrige les extraits indiqués puis renvoie le lot.", "items": item_errors,
    })
  batch = await montage_store.create_batch(str(user["id"]), body.source_id, body.title, project_id)
  renders = [
    await enqueue_render(user, v, str(batch["id"]), moment_id=item.moment_id, project_id=project_id)
    for v, item in zip(validated, body.items)
  ]
  return batch_view(batch, renders, user["is_admin"])


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: str, user: dict = Depends(require_auth)):
  batch = _owned(await montage_store.get_batch(batch_id), user, "Lot")
  return batch_view(batch, await montage_store.list_batch_renders(batch_id), user["is_admin"], await media_tokens.signer_for(user))


# ── Scenes, personal presets, crops ─────────────────────────────────────────

@router.get("/scenes/{scene_id}")
async def get_scene(scene_id: str, user: dict = Depends(require_auth)):
  row = _owned(await montage_store.get_scene(scene_id), user, "Scène")
  return scene_view(row, await montage_store.list_scene_versions(str(row["lineage_id"])))


@router.post("/user-presets", status_code=201)
async def create_user_preset(body: UserPresetRequest, user: dict = Depends(require_auth)):
  """Saves a scene as a personal preset, without its sources."""
  try:
    scene = parse_scene(body.scene, await load_limits())
  except SceneValidationError as e:
    raise_montage_error(e)
  template = template_from_scene(scene).model_dump(mode="json")
  return user_preset_view(await montage_store.create_user_preset(str(user["id"]), body.name, body.description, template))


@router.get("/user-presets")
async def list_user_presets(user: dict = Depends(require_auth)):
  return [user_preset_view(r) for r in await montage_store.list_user_presets(str(user["id"]))]


@router.get("/user-presets/{preset_id}")
async def get_user_preset(preset_id: str, user: dict = Depends(require_auth)):
  return user_preset_view(_owned(await montage_store.get_user_preset(preset_id), user, "Preset"))


@router.get("/channel-crops")
async def get_channel_crops(moment_id: str = Query(...), user: dict = Depends(require_auth)):
  """Latest crop of each layer for this content's channel, to propose by default. Empty if none."""
  try:
    moment = await load_owned_moment(moment_id, user)
  except ClipperError:
    raise HTTPException(status_code=404, detail="Contenu introuvable.")
  if not moment.get("channel_id") or not moment.get("platform"):
    return {"platform": moment.get("platform"), "channel_id": None, "slots": []}
  rows = await montage_store.latest_channel_crops(str(moment["user_id"]), moment["platform"], moment["channel_id"])
  return {
    "platform": moment["platform"], "channel_id": moment["channel_id"],
    "slots": [{"slot_index": r["slot_index"], "shape": r["shape"], "crop": r["crop"]} for r in rows],
  }


# ── Video files ──────────────────────────────────────────────────────────────

VIDEO_FILE_EXPIRED = "VIDEO_FILE_EXPIRED"


def _assert_file_available(render: dict) -> None:
  """404 if not a finished video; 410 (with the regenerate action) if its FILE expired or was removed.
  Metadata and scene still exist."""
  if render["status"] != montage_store.DONE:
    raise HTTPException(status_code=404, detail="Vidéo indisponible.")
  file_state = render.get("file_state") or FILE_AVAILABLE
  if file_state != FILE_AVAILABLE:
    raise HTTPException(status_code=410, detail={
      "code": VIDEO_FILE_EXPIRED, "file_status": file_state,
      "message": "Cette vidéo n'est plus sur le serveur (expirée ou retirée pour faire de la place).",
      "action": f"Régénère-la : POST /montage/videos/{render['id']}/regenerate.",
    })
  if not render.get("output_path") or not os.path.isfile(render["output_path"]):
    raise HTTPException(status_code=404, detail="Vidéo indisponible.")


@router.get("/storage")
async def get_my_storage(user: dict = Depends(require_auth)):
  """My space: bytes used by MY videos kept on the server (renders AND downloads, pinned ones included),
  my quota, my daily limit and my pinned videos. The list of my videos is `GET /videos`.

  `retention_days`: how long clips and montages are kept. `download_retention_days`: how long downloads are.

  Never another user's space or costs: this view only reads the calling account."""
  policy = await load_policy()
  quota_bytes = quota.effective_quota_bytes(user, policy)
  used = await quota.used_bytes(str(user["id"]))
  return {
    "used_bytes": used, "quota_bytes": quota_bytes or None, "quota_exceeded": bool(quota_bytes and used > quota_bytes),
    "retention_days": policy.render_ttl_days,              # clips and montages
    "download_retention_days": policy.downloads.ttl_days,  # downloads
    "daily_render_limit": quota.effective_daily_limit(user, policy) or None,
    "renders_today": await quota.renders_today(str(user["id"])),
    "pinned_count": await videos_store.count_pinned(str(user["id"])), "pinned_max": policy.max_pinned_videos,
    # Over the quota with a delay running: the date from which the oldest videos (pinned included) are removed.
    "over_quota_since": user.get("storage_over_since"), "eviction_at": overage.eviction_at(user),
  }


@router.delete("/videos/{render_id}/file")
async def delete_video_file(render_id: str, user: dict = Depends(require_auth)):
  """Deletes the FILE of one of my videos to free space. Metadata and scene are kept: it stays in the
  Library and can be regenerated."""
  render = _owned(await montage_store.get_render(render_id), user, "Vidéo")
  if render["status"] != montage_store.DONE:
    raise api_error(409, VIDEO_NOT_FINISHED, "Seule une vidéo terminée a un fichier à supprimer.", status=render["status"])
  if (render.get("file_state") or FILE_AVAILABLE) != FILE_AVAILABLE:
    raise api_error(409, VIDEO_FILE_ALREADY_REMOVED, "Le fichier de cette vidéo n'est déjà plus sur le serveur.",
                    file_status=render["file_state"])
  result = await retention.purge_render_files([render], "user_deleted", "deleted")
  if result.failures:
    raise api_error(500, FILE_DELETION_FAILED, "Le fichier n'a pas pu être supprimé, réessaie.")
  return {"id": render_id, "file_status": "deleted", "freed_bytes": result.freed_bytes,
          "detail": "Fichier supprimé ; la vidéo reste dans ton historique et peut être régénérée."}


@router.post("/videos/{render_id}/regenerate", status_code=201)
async def regenerate_video(render_id: str, user: dict = Depends(require_auth)):
  """Regenerates, from its SAVED scene, a video whose file expired or was removed: a new render linked
  to the former one, which stays in the history."""
  previous = _owned(await montage_store.get_render(render_id), user, "Vidéo")
  if previous["status"] != montage_store.DONE:
    raise api_error(409, VIDEO_NOT_FINISHED, "Seule une vidéo terminée peut être régénérée.", status=previous["status"])
  if (previous.get("file_state") or FILE_AVAILABLE) == FILE_AVAILABLE:
    raise api_error(409, VIDEO_FILE_PRESENT, "Cette vidéo est toujours sur le serveur : télécharge-la.",
                    action="Pour en faire une autre : POST /montage/renders/{id}/retry.")
  return await _relaunch(previous, None, user)


@router.get("/videos/{render_id}/file")
async def get_video_file(render_id: str, request: Request, token: Optional[str] = None, download: bool = False,
                         credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
                         conn=Depends(get_db)):
  """Inline playback with a signed URL (`?token=`, from `POST /videos/{id}/play-url`); `&download=1` forces
  a download with the same URL; with a JWT it downloads. Range requests are accepted."""
  render = await montage_store.get_render(render_id)
  if render is None:
    raise missing_resource(token, media_tokens.KIND_RENDER_FILE, render_id, "Vidéo indisponible.")
  by_token = await authorize_file_request(token, credentials, conn, media_tokens.KIND_RENDER_FILE, render_id, render["user_id"])
  _assert_file_available(render)                    # after the access check: it says nothing to a stranger
  if not media_tokens.is_admin_view(token):         # an administrator's reading is not the owner's
    await retention.touch_render_download(render_id)  # reading the file protects it from expiry
  title = render.get("title") or "video"
  return serve_video(request, render["output_path"], f"{title[:NAME_MAX_LENGTH]}_{render_id[:8]}.mp4",
                     inline=by_token and not download, title=title)


@router.get("/videos/{render_id}/thumbnail")
async def get_video_thumbnail(render_id: str, token: Optional[str] = None,
                              credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
                              conn=Depends(get_db)):
  """JPEG thumbnail: a signed URL (the lists' `thumbnail_url`, usable in `<img>`) or a JWT.
  It outlives the video file's expiry."""
  render = await montage_store.get_render(render_id)
  if render is None:
    raise missing_resource(token, media_tokens.KIND_RENDER_THUMBNAIL, render_id, "Vidéo indisponible.")
  await authorize_file_request(token, credentials, conn, media_tokens.KIND_RENDER_THUMBNAIL, render_id, render["user_id"])
  if render["status"] != montage_store.DONE:
    raise HTTPException(status_code=404, detail="Vidéo indisponible.")
  path = render.get("thumbnail_path")
  if not path or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible.")
  return FileResponse(path, media_type=THUMBNAIL_MEDIA_TYPE)
