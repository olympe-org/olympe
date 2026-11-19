"""Montage — rendus (lancer, suivre, annuler, relancer), envoi groupé depuis
le clipper, scènes versionnées, presets personnels, recadrages mémorisés et
« Mes vidéos ». Le suivi en direct passe par /tracking/render/{id}.

Accès : propriétaire ou admin ; un élément d'un autre compte renvoie 404.
Jamais de coût ni de token dans ces réponses."""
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
from ..montage.errors import SCENE_INVALID, SceneValidationError
from ..montage.launch import ValidatedScene, assert_renders_enabled, enqueue_render, validate_for_launch
from ..montage.limits import load_limits
from ..montage.moments import load_owned_moment
from ..montage.presets import template_from_scene
from ..montage.validation import parse_scene
from ..montage.views import FILE_AVAILABLE, batch_view, file_summary, render_view, scene_view, user_preset_view, video_view
from ..montage_task_handler import RELATED_ENTITY_TYPE
from ..services.clipper_errors import ClipperError
from ..services.email import build_montage_file_link, verify_download_token
from ..storage import quota, retention
from ..storage.settings import load_policy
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


class RetryRequest(BaseModel):
  scene: Optional[dict] = None  # scène modifiée -> nouvelle version ; absente -> relance à l'identique


class BatchItem(BaseModel):
  moment_id: str
  scene: dict


class BatchRequest(BaseModel):
  source_id: str
  title: Optional[str] = Field(None, max_length=NAME_MAX_LENGTH)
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


async def _validated(user: dict, payload: dict, source_id: Optional[str] = None) -> ValidatedScene:
  try:
    return await validate_for_launch(user, payload, await load_limits(), expected_source_id=source_id)
  except ClipperError as e:
    raise_montage_error(e)


# ── Rendus ───────────────────────────────────────────────────────────────────

@router.post("/renders", status_code=201)
async def create_render(body: RenderRequest, user: dict = Depends(require_auth)):
  """Lance le rendu d'une scène (lot d'un seul rendu, un mail à la fin)."""
  await _launch_guard(user)
  validated = await _validated(user, body.scene)
  batch = await montage_store.create_batch(str(user["id"]), None, body.title)
  render = await enqueue_render(user, validated, str(batch["id"]))
  return render_view(render, user["is_admin"])


@router.get("/renders/{render_id}")
async def get_render(render_id: str, user: dict = Depends(require_auth)):
  render = await _owned_render(render_id, user)
  task = await task_queue.get_latest_task_for_entity(RELATED_ENTITY_TYPE, render_id) if user["is_admin"] else None
  return render_view(render, user["is_admin"], task)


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
  batch = await montage_store.create_batch(owner["id"], batch_row.get("source_id"), batch_row.get("title"))
  render = await enqueue_render(
    owner, validated, str(batch["id"]), moment_id=previous.get("moment_id") and str(previous["moment_id"]),
    lineage_id=str(scene_row["lineage_id"]), previous_render_id=render_id,
    existing_scene_id=None if scene_override is not None else str(scene_row["id"]),
  )
  return render_view(render, user["is_admin"])


# ── Envoi groupé depuis le clipper ──────────────────────────────────────────

@router.post("/batches", status_code=201)
async def create_batch(body: BatchRequest, user: dict = Depends(require_auth)):
  """Un rendu par extrait choisi, chacun avec sa scène. TOUT le lot est
  validé avant de lancer quoi que ce soit (erreurs par extrait) ; ensuite
  chaque rendu est indépendant (un échec n'arrête pas les autres)."""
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
  batch = await montage_store.create_batch(str(user["id"]), body.source_id, body.title)
  renders = [
    await enqueue_render(user, v, str(batch["id"]), moment_id=item.moment_id)
    for v, item in zip(validated, body.items)
  ]
  return batch_view(batch, renders, user["is_admin"])


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: str, user: dict = Depends(require_auth)):
  batch = _owned(await montage_store.get_batch(batch_id), user, "Lot")
  return batch_view(batch, await montage_store.list_batch_renders(batch_id), user["is_admin"])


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


# ── Mes vidéos ──────────────────────────────────────────────────────────────

@router.get("/videos")
async def list_videos(
  limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
  user_id: Optional[str] = Query(None, description="Admin uniquement : vidéos d'un compte (toutes si absent)"),
  user: dict = Depends(require_auth),
):
  """Toutes les vidéos prêtes (clipper et montage classique), plus récentes d'abord."""
  if user_id and not user["is_admin"]:
    raise HTTPException(status_code=403, detail="Accès refusé.")
  target = user_id if user["is_admin"] else str(user["id"])
  rows = await montage_store.list_videos(target, limit, offset)
  ttl_days = (await load_policy()).render_ttl_days
  items = []
  for row in rows:
    item = video_view(row, ttl_days)
    if user["is_admin"]:
      item["user_id"] = str(row["user_id"])
    items.append(item)
  return {"total": await montage_store.count_videos(target), "items": items}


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


async def _ready_video(render_id: str, user: dict) -> dict:
  render = await _owned_render(render_id, user)
  _assert_file_available(render)
  return render


@router.get("/videos/{render_id}")
async def get_video(render_id: str, user: dict = Depends(require_auth)):
  render = _owned(await montage_store.get_render(render_id), user, "Vidéo")
  if render["status"] != montage_store.DONE:
    raise HTTPException(status_code=404, detail="Vidéo indisponible.")
  # Une vidéo expirée reste consultable (métadonnées, scène, bouton Régénérer) :
  # seul son fichier n'existe plus.
  ttl_days = (await load_policy()).render_ttl_days
  view = video_view(render, ttl_days)
  view["render"] = render_view(render, user["is_admin"], ttl_days=ttl_days)
  return view


@router.get("/storage")
async def get_my_storage(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                         user: dict = Depends(require_auth)):
  """Espace utilisé par MES rendus conservés sur le serveur, mon quota, et mes
  vidéos (taille, statut du fichier, date d'expiration). Jamais l'espace ni
  les coûts d'un autre utilisateur — cette vue ne lit que le compte appelant."""
  policy = await load_policy()
  quota_bytes = quota.effective_quota_bytes(user, policy)
  used = await quota.used_bytes(str(user["id"]))
  rows = await quota.list_user_videos(str(user["id"]), limit, offset)
  videos = []
  for row in rows:
    view = file_summary(row, policy.render_ttl_days)
    is_download = row.get("kind") == "download"
    videos.append({
      "id": str(row["id"]), "kind": row.get("kind", "render"), "title": row.get("title"), "file_size_bytes": row.get("file_size_bytes"),
      "file_status": view["file_status"], "file_status_label": view["file_status_label"],
      "expires_at": view["expires_at"], "finished_at": row.get("finished_at"),
      "file_deleted_at": row.get("file_deleted_at"), "can_regenerate": view["can_regenerate"],
      "thumbnail_url": None if is_download else f"/montage/videos/{row['id']}/thumbnail",
      "file_url": (f"/jobs/{row['id']}/download" if is_download else f"/montage/videos/{row['id']}/file") if view["file_available"] else None,
      "regenerate_url": (f"/jobs/{row['id']}/regenerate" if is_download else f"/montage/videos/{row['id']}/regenerate") if view["can_regenerate"] else None,
    })
  return {
    "used_bytes": used, "quota_bytes": quota_bytes or None, "quota_exceeded": bool(quota_bytes and used > quota_bytes),
    "retention_days": policy.render_ttl_days,
    "daily_render_limit": quota.effective_daily_limit(user, policy) or None,
    "renders_today": await quota.renders_today(str(user["id"])),
    "videos": videos,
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


async def _file_access(render_id: str, token: Optional[str], credentials, conn) -> tuple[dict, bool]:
  """(rendu, accès par jeton) — jeton de lien (lecture inline) ou JWT."""
  if token:
    render = await montage_store.get_render(render_id)
    if media_tokens.verify_media_token(token, media_tokens.KIND_RENDER_FILE, render_id) is not None:
      # URL signée de lecture (liée à l'utilisateur) : propriétaire (ou admin) re-vérifié.
      if render is None:
        raise HTTPException(status_code=404, detail="Vidéo indisponible.")
      media_tokens.authorize_media_token(
        token, media_tokens.KIND_RENDER_FILE, render_id, render["user_id"], await media_tokens.load_token_user(token))
    elif verify_download_token(token) != render_id:  # lien de partage (mail) : non lié à un compte
      raise HTTPException(status_code=403, detail="Lien invalide ou expiré.")
    if render is None or render["status"] != montage_store.DONE:
      raise HTTPException(status_code=404, detail="Vidéo indisponible.")
    return render, True
  if not credentials:
    raise HTTPException(status_code=401, detail="Authentification requise.")
  user = await require_auth(credentials, conn)
  return await _ready_video(render_id, user), False


@router.get("/videos/{render_id}/file")
async def get_video_file(render_id: str, request: Request, token: Optional[str] = None,
                         credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
                         conn=Depends(get_db)):
  """Lecture (jeton) ou téléchargement (JWT), requêtes Range acceptées."""
  render, by_token = await _file_access(render_id, token, credentials, conn)
  _assert_file_available(render)
  await retention.touch_render_download(render_id)  # protège ce fichier de l'expiration pendant la lecture
  title = render.get("title") or "video"
  return serve_video(request, render["output_path"], f"{title[:NAME_MAX_LENGTH]}_{render_id[:8]}.mp4", inline=by_token, title=title)


@router.get("/videos/{render_id}/thumbnail")
async def get_video_thumbnail(render_id: str, token: Optional[str] = None,
                              credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
                              conn=Depends(get_db)):
  render, _ = await _file_access(render_id, token, credentials, conn)
  path = render.get("thumbnail_path")
  if not path or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible.")
  return FileResponse(path, media_type=THUMBNAIL_MEDIA_TYPE)


@router.post("/videos/{render_id}/play-url")
async def get_video_play_url(render_id: str, user: dict = Depends(require_auth)):
  """URL signée de lecture pour `<video src>` : liée à cet utilisateur et à cette
  vidéo, valable `storage_media_url_ttl_hours`. Contrairement à /share-link (lien
  de partage de 48 h, utilisable par n'importe qui), elle ne sort pas du compte."""
  await _ready_video(render_id, user)
  policy = await load_policy()
  token, expires_at = media_tokens.create_media_token(
    str(user["id"]), media_tokens.KIND_RENDER_FILE, render_id, policy.media_url_ttl_hours, user.get("token_version"))
  return media_tokens.media_url_response(f"/montage/videos/{render_id}/file", token, expires_at)


@router.get("/videos/{render_id}/share-link")
async def get_video_share_link(render_id: str, user: dict = Depends(require_auth)):
  await _ready_video(render_id, user)
  url, expires_at = build_montage_file_link(render_id)
  return {"url": url, "expires_at": expires_at.isoformat()}
