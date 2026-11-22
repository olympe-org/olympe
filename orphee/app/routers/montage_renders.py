"""Montage: renders (launch, follow, cancel, relaunch), batches from the clipper, versioned scenes,
personal presets, remembered crops, and video files (playback, download, thumbnail, regeneration).

The "My videos" LIST, pinning and sharing are in routers/videos.py. Live tracking goes through
/tracking/render/{id}.

Access: the owner or an admin; another account's item is a 404. Responses never carry costs or tokens."""
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .. import media_tokens, montage_store, task_queue
from ..auth import require_auth
from ..db import get_db
from ..file_serving import serve_video
from ..media_access import authorize_file_request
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
from ..storage import quota, retention
from ..storage.settings import load_policy
from ..videos import store as videos_store
from .montage import raise_montage_error

router = APIRouter()

THUMBNAIL_MEDIA_TYPE = "image/jpeg"
ACTIVE_TASK_STATUSES = ("queued", "leased", "running")
MAX_BATCH_ITEMS = 50
NAME_MAX_LENGTH = 100


# ── Schémas ──────────────────────────────────────────────────────────────────

class RenderRequest(BaseModel):
  scene: dict
  title: Optional[str] = Field(None, max_length=NAME_MAX_LENGTH)
  project_id: Optional[str] = Field(None, description="The project the render starts from (optional)")


class RetryRequest(BaseModel):
  scene: Optional[dict] = None  # scène modifiée -> nouvelle version ; absente -> relance à l'identique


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


# ── Accès ────────────────────────────────────────────────────────────────────

def _owned(row: Optional[dict], user: dict, label: str) -> dict:
  if row is None or (str(row["user_id"]) != str(user["id"]) and not user["is_admin"]):
    raise HTTPException(status_code=404, detail=f"{label} introuvable.")
  return row


async def _owned_render(render_id: str, user: dict) -> dict:
  return _owned(await montage_store.get_render(render_id), user, "Rendu")


async def _launch_guard(user: Optional[dict] = None, count: int = 1) -> None:
  """Kill switch, puis limite quotidienne de rendus (tout ou rien pour un lot)."""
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


# ── Rendus ───────────────────────────────────────────────────────────────────

@router.post("/renders", status_code=201)
async def create_render(body: RenderRequest, user: dict = Depends(require_auth)):
  """Lance le rendu d'une scène (lot d'un seul rendu, un mail à la fin)."""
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
  return render_view(render, user["is_admin"], task, signer=await media_tokens.signer_for(user))


@router.post("/renders/{render_id}/cancel")
async def cancel_render(render_id: str, user: dict = Depends(require_auth)):
  render = await _owned_render(render_id, user)
  task = await task_queue.get_latest_task_for_entity(RELATED_ENTITY_TYPE, render_id)
  if render["status"] in montage_store.TERMINAL_STATUSES or task is None or task["status"] not in ACTIVE_TASK_STATUSES:
    raise HTTPException(status_code=409, detail=f"Ce rendu n'est pas en cours (statut : {render['status']}).")
  await task_queue.cancel_task(str(task["id"]))
  return {"id": render_id, "detail": "Annulation demandée."}


@router.post("/renders/{render_id}/retry", status_code=201)
async def retry_render(render_id: str, body: RetryRequest, user: dict = Depends(require_auth)):
  """Relance un rendu terminé (échec, annulation ou réussite) : nouvelle
  ligne de rendu, l'ancienne est conservée. Avec `scene` : nouvelle version
  de la scène (même lignée) ; sans : même version."""
  previous = await _owned_render(render_id, user)
  if previous["status"] not in montage_store.TERMINAL_STATUSES:
    raise HTTPException(status_code=409, detail="Ce rendu est encore en cours.")
  return await _relaunch(previous, body.scene, user)


async def _relaunch(previous: dict, scene_override: Optional[dict], user: dict) -> dict:
  render_id = str(previous["id"])
  await _launch_guard(user)
  scene_row = await montage_store.get_scene(str(previous["scene_id"]))
  owner = {"id": str(previous["user_id"]), "is_admin": user["is_admin"]}
  batch_row = await montage_store.get_batch(str(previous["batch_id"]))
  validated = await _validated(owner, scene_override if scene_override is not None else scene_row["scene"],
                               str(batch_row["source_id"]) if batch_row.get("source_id") else None)
  project_id = str(previous["project_id"]) if previous.get("project_id") else None  # a relaunch stays in the original project
  batch = await montage_store.create_batch(owner["id"], batch_row.get("source_id"), batch_row.get("title"), project_id)
  render = await enqueue_render(
    owner, validated, str(batch["id"]), moment_id=previous.get("moment_id") and str(previous["moment_id"]),
    lineage_id=str(scene_row["lineage_id"]), previous_render_id=render_id,
    existing_scene_id=None if scene_override is not None else str(scene_row["id"]), project_id=project_id,
  )
  return render_view(render, user["is_admin"])


# ── Envoi groupé depuis le clipper ──────────────────────────────────────────

@router.post("/batches", status_code=201)
async def create_batch(body: BatchRequest, user: dict = Depends(require_auth)):
  """Un rendu par extrait choisi, chacun avec sa scène. TOUT le lot est
  validé avant de lancer quoi que ce soit (erreurs par extrait) ; ensuite
  chaque rendu est indépendant (un échec n'arrête pas les autres)."""
  project_id = await _launch_project_id(user, body.project_id)
  await _launch_guard(user, len(body.items))      # limite du jour : le lot entier, ou rien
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


# ── Scènes, presets personnels, recadrages ──────────────────────────────────

@router.get("/scenes/{scene_id}")
async def get_scene(scene_id: str, user: dict = Depends(require_auth)):
  row = _owned(await montage_store.get_scene(scene_id), user, "Scène")
  return scene_view(row, await montage_store.list_scene_versions(str(row["lineage_id"])))


@router.post("/user-presets", status_code=201)
async def create_user_preset(body: UserPresetRequest, user: dict = Depends(require_auth)):
  """Enregistre une scène comme preset personnel (sans ses sources)."""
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
  """Dernier recadrage utilisé par couche pour la chaîne de ce contenu —
  à proposer par défaut. Liste vide si rien n'est mémorisé."""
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
  """404 si ce n'est pas une vidéo terminée ; 410 (avec `Régénérer`) si son
  FICHIER a expiré / été retiré — les métadonnées et la scène existent
  toujours, seul le fichier a disparu."""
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

  Never another user's space or costs: this view only reads the calling account."""
  policy = await load_policy()
  quota_bytes = quota.effective_quota_bytes(user, policy)
  used = await quota.used_bytes(str(user["id"]))
  return {
    "used_bytes": used, "quota_bytes": quota_bytes or None, "quota_exceeded": bool(quota_bytes and used > quota_bytes),
    "retention_days": policy.render_ttl_days,
    "daily_render_limit": quota.effective_daily_limit(user, policy) or None,
    "renders_today": await quota.renders_today(str(user["id"])),
    "pinned_count": await videos_store.count_pinned(str(user["id"])), "pinned_max": policy.max_pinned_videos,
  }


@router.delete("/videos/{render_id}/file")
async def delete_video_file(render_id: str, user: dict = Depends(require_auth)):
  """Supprime le FICHIER d'une de mes vidéos (libère de l'espace). Les
  métadonnées et la scène sont conservées : la vidéo reste dans « Mes vidéos »
  et peut être régénérée."""
  render = _owned(await montage_store.get_render(render_id), user, "Vidéo")
  if render["status"] != montage_store.DONE:
    raise HTTPException(status_code=409, detail="Seule une vidéo terminée a un fichier à supprimer.")
  if (render.get("file_state") or FILE_AVAILABLE) != FILE_AVAILABLE:
    raise HTTPException(status_code=409, detail="Le fichier de cette vidéo n'est déjà plus sur le serveur.")
  result = await retention.purge_render_files([render], "user_deleted", "deleted")
  if result.failures:
    raise HTTPException(status_code=500, detail="Le fichier n'a pas pu être supprimé, réessaie.")
  return {"id": render_id, "file_status": "deleted", "freed_bytes": result.freed_bytes,
          "detail": "Fichier supprimé ; la vidéo reste dans ton historique et peut être régénérée."}


@router.post("/videos/{render_id}/regenerate", status_code=201)
async def regenerate_video(render_id: str, user: dict = Depends(require_auth)):
  """« Régénérer » : relance un rendu à partir de la scène SAUVEGARDÉE d'une
  vidéo dont le fichier a expiré ou été retiré (nouvelle ligne de rendu liée à
  l'ancienne, qui reste dans l'historique)."""
  previous = _owned(await montage_store.get_render(render_id), user, "Vidéo")
  if previous["status"] != montage_store.DONE:
    raise HTTPException(status_code=409, detail="Seule une vidéo terminée peut être régénérée.")
  if (previous.get("file_state") or FILE_AVAILABLE) == FILE_AVAILABLE:
    raise HTTPException(status_code=409, detail="Cette vidéo est toujours sur le serveur : télécharge-la, ou relance-la via /retry.")
  return await _relaunch(previous, None, user)


@router.get("/videos/{render_id}/file")
async def get_video_file(render_id: str, request: Request, token: Optional[str] = None, download: bool = False,
                         credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
                         conn=Depends(get_db)):
  """Inline playback with a signed URL (`?token=`, from `POST /videos/{id}/play-url`); `&download=1` forces
  a download with the same URL; with a JWT it downloads. Range requests are accepted."""
  render = await montage_store.get_render(render_id)
  if render is None or render["status"] != montage_store.DONE:
    raise HTTPException(status_code=404, detail="Vidéo indisponible.")
  by_token = await authorize_file_request(token, credentials, conn, media_tokens.KIND_RENDER_FILE, render_id, render["user_id"])
  _assert_file_available(render)
  await retention.touch_render_download(render_id)  # protège ce fichier de l'expiration pendant la lecture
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
  if render is None or render["status"] != montage_store.DONE:
    raise HTTPException(status_code=404, detail="Vidéo indisponible.")
  await authorize_file_request(token, credentials, conn, media_tokens.KIND_RENDER_THUMBNAIL, render_id, render["user_id"])
  path = render.get("thumbnail_path")
  if not path or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible.")
  return FileResponse(path, media_type=THUMBNAIL_MEDIA_TYPE)
