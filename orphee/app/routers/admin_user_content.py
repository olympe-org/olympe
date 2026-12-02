"""What an administrator sees and does on ONE account's content: `/admin/users/{user_id}/...`.

The user routes only serve the caller's own data, administrators included; this is the only door to
somebody else's. Every route:
- requires an administrator (403 otherwise);
- answers 404 for an unknown account, or for an item that is not that account's;
- writes the journal (orphee_admin_access_log) BEFORE answering: no journal, no answer.

The video routes are read only (no share, pin or deletion; the user's share link is never shown).
Their signed addresses are the only ones that open another account's file: the token says so
(`adm`), lasts ADMIN_MEDIA_URL_TTL_MINUTES, works while the account is still an administrator, and
reading through it does not count as the owner using the file."""
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .. import account_offer, admin_access, config, media_tokens, montage_store, task_queue, tracking_feed
from ..api_models import ApiModel
from ..http_errors import api_error
from ..montage.views import render_view
from ..storage import overage
from ..storage.settings import Policy, load_policy
from ..videos import store
from ..videos.constants import KIND_DOWNLOAD, VIDEO_NOT_FOUND, VIDEO_NOT_READY
from ..videos.views import file_url, video_item
from . import clipper, montage_renders, tracking, video as video_router
from .admin import require_admin

router = APIRouter()


class AdminVideoCounts(ApiModel):
  all: int
  clip: int
  montage: int
  download: int
  pinned: int


class AdminVideos(ApiModel):
  total: int
  counts: AdminVideoCounts      # no `shared`: an administrator is never shown the user's links
  items: list[dict]
  media_expires_at: datetime


class PlayUrl(ApiModel):
  url: str
  expires_at: datetime


class OfferBody(ApiModel):
  offer: Literal["free", "creator", "pro"]


class OfferOut(ApiModel):
  offer: Literal["free", "creator", "pro"]


@router.get("/offer", response_model=OfferOut)
async def get_offer(user_id: str, admin: dict = Depends(require_admin)):
  """The offer of the account: `free` when it was never attached to one (its limits are then the global ones)."""
  return {"offer": account_offer.current(await _target(user_id))}


@router.put("/offer", status_code=204)
async def set_offer(user_id: str, body: OfferBody, admin: dict = Depends(require_admin)):
  """Attaches the account to an offer: monthly credits written, storage quota and renders per day taken from the
  offer (the account's own adjustments keep priority). The free offer's 60 credits are given once. If the account
  then exceeds its storage, it is warned and its oldest videos go after STORAGE_OVERAGE_GRACE_DAYS
  (docs/offres.md). Journaled. `404 USER_NOT_FOUND`, `422` for an unknown offer."""
  target = await _target(user_id)
  await admin_access.record(admin, target, f"offer.set:{body.offer}")
  await account_offer.apply(str(target["id"]), body.offer, str(admin["id"]))
  await overage.check_user(str(target["id"]))
  return Response(status_code=204)


def _not_found(code: str = "USER_NOT_FOUND", message: str = "Compte introuvable."):
  return api_error(404, code, message)


async def _target(user_id: str) -> dict:
  account = await admin_access.get_account(user_id)
  if account is None:
    raise _not_found()
  return account


async def _item_of(target: dict, loader, item_id: str, message: str) -> dict:
  """The row `item_id` if it belongs to the target account, else 404."""
  try:
    uuid.UUID(item_id)
  except ValueError:
    raise _not_found("NOT_FOUND", message)
  row = await loader(item_id)
  if row is None or str(row["user_id"]) != str(target["id"]):
    raise _not_found("NOT_FOUND", message)
  return row


async def _video_of(target: dict, video_id: str, policy: Policy) -> dict:
  try:
    uuid.UUID(video_id)
  except ValueError:
    raise _not_found(VIDEO_NOT_FOUND, "Vidéo introuvable.")
  row = await store.get_video(video_id, policy)
  if row is None or str(row["user_id"]) != str(target["id"]):
    raise _not_found(VIDEO_NOT_FOUND, "Vidéo introuvable.")
  return row


def _admin_item(row: dict, signer: media_tokens.MediaSigner, admin: dict) -> dict:
  """The same item as `GET /videos`, without what only its owner may use."""
  item = video_item(row, signer, admin)
  item.update(share=None, file_url=None, regenerate_url=None)   # play through the admin play-url
  return item


# ── Videos (read only) ───────────────────────────────────────────────────────

@router.get("/videos", response_model=AdminVideos)
async def list_user_videos(
  user_id: str,
  kind: Optional[Literal["render", "download"]] = Query(None),
  status: Optional[Literal["ready", "expired", "evicted", "deleted"]] = Query(None),
  pinned: Optional[bool] = Query(None),
  project_id: Optional[uuid.UUID] = Query(None),
  q: Optional[str] = Query(None, max_length=100),
  created_after: Optional[datetime] = Query(None),
  created_before: Optional[datetime] = Query(None),
  origin: Optional[Literal["clip", "montage", "download"]] = Query(None),
  sort: Literal["created_at", "finished_at", "title", "duration", "size", "expires_at"] = Query("created_at"),
  order: Literal["asc", "desc"] = Query("desc"),
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  admin: dict = Depends(require_admin),
):
  """That account's videos, with the filters of `GET /videos` except `shared`, and its `counts`."""
  target = await _target(user_id)
  await admin_access.record(admin, target, "videos.list")
  policy = await load_policy()
  filters = {"kind": kind, "status": status, "pinned": pinned, "project_id": str(project_id) if project_id else None,
             "q": q, "created_after": created_after, "created_before": created_before, "origin": origin}
  rows, total = await store.list_videos(str(target["id"]), filters, sort, order == "desc", limit, offset,
                                        policy)
  counts = await store.library_counts(str(target["id"]), filters, policy)
  del counts["shared"]                       # nothing about the user's links, not even their number
  signer = media_tokens.MediaSigner.for_admin(admin, str(target["id"]), config.ADMIN_MEDIA_URL_TTL_MINUTES)
  return {"total": total, "counts": counts, "items": [_admin_item(r, signer, admin) for r in rows],
          "media_expires_at": signer.expires_at}


@router.get("/videos/{video_id}")
async def get_user_video(user_id: str, video_id: str, admin: dict = Depends(require_admin)):
  target = await _target(user_id)
  policy = await load_policy()
  row = await _video_of(target, video_id, policy)
  await admin_access.record(admin, target, "videos.detail", video_id)
  signer = media_tokens.MediaSigner.for_admin(admin, str(target["id"]), config.ADMIN_MEDIA_URL_TTL_MINUTES)
  item = _admin_item(row, signer, admin)
  if row["kind"] != KIND_DOWNLOAD:
    render = await montage_store.get_render(video_id)
    item["render"] = render_view(render, True, ttl_days=policy.render_ttl_days, signer=signer)
    if item["render"].get("video"):
      item["render"]["video"]["can_regenerate"] = item["can_regenerate"]
    if "file_url" in item["render"]:
      item["render"]["file_url"] = None
  item["media_expires_at"] = signer.expires_at
  return item


@router.post("/videos/{video_id}/play-url", response_model=PlayUrl)
async def get_user_video_play_url(user_id: str, video_id: str, admin: dict = Depends(require_admin)):
  """A short-lived address to watch it (`&download=1` to download). `409` when the file is gone."""
  target = await _target(user_id)
  row = await _video_of(target, video_id, await load_policy())
  if (row["file_state"] or "available") != "available":
    raise api_error(409, VIDEO_NOT_READY, "Le fichier de cette vidéo n'est plus sur le serveur.",
                    file_status=row["file_state"])
  await admin_access.record(admin, target, "videos.play_url", video_id)
  kind = media_tokens.KIND_JOB_FILE if row["kind"] == KIND_DOWNLOAD else media_tokens.KIND_RENDER_FILE
  signer = media_tokens.MediaSigner.for_admin(admin, str(target["id"]), config.ADMIN_MEDIA_URL_TTL_MINUTES)
  return {"url": signer.url(kind, video_id, file_url(row["kind"], video_id)), "expires_at": signer.expires_at}


# ── What is under way (read only) ────────────────────────────────────────────

class CancelAction(ApiModel):
  method: Literal["POST", "DELETE"]
  url: str


class AdminTask(ApiModel):
  kind: Literal["download", "analysis", "render"]
  id: str
  title: Optional[str] = None
  status: Literal["queued", "running"]
  phase: str
  progress: Optional[float] = None
  step: Optional[str] = None
  message: Optional[str] = None
  queue_position: Optional[int] = None
  cancel_requested: bool = False          # asked, and the worker has not stopped it yet
  created_at: datetime
  cancel: CancelAction                    # the admin route that stops it


class AdminTasks(ApiModel):
  total: int
  items: list[AdminTask]


_ENTITY = {"download": "video_job", "analysis": "clipper_source", "render": montage_renders.RELATED_ENTITY_TYPE}

_CANCEL = {
  "download": ("DELETE", "/admin/users/{user}/jobs/{item}"),
  "analysis": ("POST", "/admin/users/{user}/analyses/{item}/cancel"),
  "render": ("POST", "/admin/users/{user}/renders/{item}/cancel"),
}


@router.get("/tasks", response_model=AdminTasks)
async def list_user_tasks(user_id: str, admin: dict = Depends(require_admin)):
  """The account's downloads, analyses and renders that are queued or running, each with its kind and
  the route that cancels it. No picture, no file address, nothing of their content."""
  target = await _target(user_id)
  await admin_access.record(admin, target, "tasks.list")
  owner = str(target["id"])
  listed = await tracking_feed.list_items(owner, datetime.now(timezone.utc), config.ADMIN_TASKS_MAX_ITEMS)
  items = []
  for row in listed:
    if row["kind"] not in _CANCEL or not row["active"]:
      continue
    item_id = str(row["id"])
    try:
      state = await tracking.load(row["kind"], item_id, target)
    except HTTPException:             # gone since the list was read
      continue
    if state["status"] not in (tracking.QUEUED, tracking.RUNNING):
      continue
    method, url = _CANCEL[row["kind"]]
    task = await task_queue.get_latest_task_for_entity(_ENTITY[row["kind"]], item_id)
    items.append({
      **{key: state.get(key) for key in ("kind", "id", "status", "phase", "progress", "step", "message")},
      "title": row["title"], "created_at": row["created_at"],
      "queue_position": (state.get("queue") or {}).get("position"),
      "cancel_requested": bool(task and task.get("cancel_requested")),
      "cancel": {"method": method, "url": url.format(user=owner, item=item_id)},
    })
  return {"total": len(items), "items": items}


# ── Failed renders (read only) ───────────────────────────────────────────────

class AdminFailedRender(ApiModel):
  id: str
  title: Optional[str] = None             # the render's, else its batch's
  created_at: datetime
  finished_at: Optional[datetime] = None
  error: Optional[str] = None             # the message the owner reads
  error_code: Optional[str] = None
  relaunched_id: Optional[str] = None     # the latest render started from this one, if any
  relaunched_status: Optional[str] = None
  retry: CancelAction                     # the route that relaunches it


class AdminFailedRenders(ApiModel):
  total: int
  items: list[AdminFailedRender]


@router.get("/renders/failed", response_model=AdminFailedRenders)
async def list_user_failed_renders(
  user_id: str,
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  admin: dict = Depends(require_admin),
):
  """The account's failed renders, latest first: they appear neither in `…/videos` (finished videos)
  nor in `…/tasks` (queued or running)."""
  target = await _target(user_id)
  await admin_access.record(admin, target, "renders.failed.list")
  owner = str(target["id"])
  rows, total = await montage_store.list_failed_renders(owner, limit, offset)
  return {"total": total, "items": [
    {**row, "id": str(row["id"]), "relaunched_id": str(row["relaunched_id"]) if row["relaunched_id"] else None,
     "retry": {"method": "POST", "url": f"/admin/users/{owner}/renders/{row['id']}/retry"}}
    for row in rows]}


# ── Actions an administrator could already do through the user routes ────────

@router.delete("/jobs/{job_id}")
async def delete_user_job(user_id: str, job_id: str, admin: dict = Depends(require_admin)):
  """Cancels a running download, or deletes it. Replaces the bypass of `DELETE /jobs/{id}`."""
  target = await _target(user_id)
  job = await _item_of(target, video_router.db_get_job, job_id, "Job introuvable.")
  await admin_access.record(admin, target, "jobs.delete", job_id)
  return await video_router.cancel_or_delete_job(job_id, job, by_admin=True)


@router.post("/renders/{render_id}/cancel")
async def cancel_user_render(user_id: str, render_id: str, admin: dict = Depends(require_admin)):
  target = await _target(user_id)
  await _item_of(target, montage_store.get_render, render_id, "Rendu introuvable.")
  await admin_access.record(admin, target, "renders.cancel", render_id)
  return await montage_renders.cancel_render(render_id, target)


@router.post("/renders/{render_id}/retry", status_code=201)
async def retry_user_render(user_id: str, render_id: str, admin: dict = Depends(require_admin)):
  """Relaunches the SAME scene (an administrator never edits a user's scene). The account's own
  rules and limits apply."""
  target = await _target(user_id)
  await _item_of(target, montage_store.get_render, render_id, "Rendu introuvable.")
  await admin_access.record(admin, target, "renders.retry", render_id)
  return await montage_renders.retry_render(render_id, montage_renders.RetryRequest(), target)


@router.post("/renders/{render_id}/regenerate", status_code=201)
async def regenerate_user_render(user_id: str, render_id: str, admin: dict = Depends(require_admin)):
  target = await _target(user_id)
  await _item_of(target, montage_store.get_render, render_id, "Vidéo introuvable.")
  await admin_access.record(admin, target, "renders.regenerate", render_id)
  return await montage_renders.regenerate_video(render_id, target)


@router.delete("/renders/{render_id}/file")
async def delete_user_render_file(user_id: str, render_id: str, admin: dict = Depends(require_admin)):
  target = await _target(user_id)
  await _item_of(target, montage_store.get_render, render_id, "Vidéo introuvable.")
  await admin_access.record(admin, target, "renders.delete_file", render_id)
  return await montage_renders.delete_video_file(render_id, target)


@router.post("/analyses/{source_id}/cancel")
async def cancel_user_analysis(user_id: str, source_id: str, admin: dict = Depends(require_admin)):
  target = await _target(user_id)
  await _item_of(target, clipper.clipper_store.db_get_source, source_id, "Source introuvable.")
  await admin_access.record(admin, target, "analyses.cancel", source_id)
  return await clipper.cancel_source_analysis(source_id, target)


@router.post("/analyses/{source_id}/prepare", status_code=202)
async def prepare_user_analysis_files(user_id: str, source_id: str, admin: dict = Depends(require_admin)):
  """Downloads an expired source's video again (no AI call, free)."""
  target = await _target(user_id)
  await _item_of(target, clipper.clipper_store.db_get_source, source_id, "Source introuvable.")
  await admin_access.record(admin, target, "analyses.prepare", source_id)
  return await clipper.prepare_source_files(source_id, target)
