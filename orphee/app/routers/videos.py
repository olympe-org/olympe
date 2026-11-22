"""Unified "My videos": renders (`kind` = render) and plain downloads (`kind` = download) in ONE list
with filters and sorting, pinning, share links v2 and a signed playback URL. A link's public page
lives in routers/shared.py.

Access: the owner. An admin can read (list, detail) but never pins or shares for someone else.
Another account's video is a 404. Responses never carry AI costs or tokens."""
import uuid
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import media_tokens, montage_store
from ..auth import require_auth
from ..http_errors import api_error
from ..montage.views import render_view
from ..storage.settings import Policy, load_policy
from ..videos import shares, store
from ..videos.constants import DEFAULT_SHARE_DURATION, KIND_DOWNLOAD, PIN_LIMIT_REACHED, VIDEO_NOT_FOUND, VIDEO_NOT_READY
from ..videos.views import file_url, share_view, video_item
from . import montage_renders, video as video_router

router = APIRouter()

ShareDuration = Literal["24h", "48h", "7d", "until_file_expires"]  # same as videos.constants.SHARE_DURATIONS (a test keeps them in sync)


class ShareRequest(BaseModel):
  duration: ShareDuration = DEFAULT_SHARE_DURATION


# ── Helpers ──────────────────────────────────────────────────────────────────

def _not_found() -> HTTPException:
  return api_error(404, VIDEO_NOT_FOUND, "Vidéo introuvable.")


async def _load(video_id: str, user: dict, policy: Policy, owner_only: bool = False) -> dict:
  """The video (unified row), or 404 if it does not exist or is not the caller's.

  An admin can read other accounts' videos but never act on them (`owner_only`)."""
  try:
    uuid.UUID(video_id)
  except ValueError:
    raise _not_found()

  row = await store.get_video(video_id, policy.render_ttl_days)
  mine = row is not None and str(row["user_id"]) == str(user["id"])
  if row is None or not (mine or (user["is_admin"] and not owner_only)):
    raise _not_found()
  return row


def _require_ready(row: dict) -> None:
  if (row["file_state"] or "available") != "available":
    raise api_error(409, VIDEO_NOT_READY, "Le fichier de cette vidéo n'est plus sur le serveur.",
                    action="Régénère-la (POST /videos/{id}/regenerate).", file_status=row["file_state"])


def _signer(user: dict, policy: Policy) -> media_tokens.MediaSigner:
  return media_tokens.MediaSigner.create(user, policy.media_url_ttl_hours)


# ── List and detail ──────────────────────────────────────────────────────────

@router.get("")
async def list_videos(
  kind: Optional[Literal["render", "download"]] = Query(None, description="Type of video"),
  status: Optional[Literal["ready", "expired", "evicted", "deleted"]] = Query(None, description="State of the file"),
  pinned: Optional[bool] = Query(None),
  project_id: Optional[uuid.UUID] = Query(None),
  q: Optional[str] = Query(None, max_length=100, description="Search in the title"),
  created_after: Optional[datetime] = Query(None),
  created_before: Optional[datetime] = Query(None),
  sort: Literal["created_at", "finished_at", "title", "duration", "size", "expires_at"] = Query("created_at"),
  order: Literal["asc", "desc"] = Query("desc"),
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  user_id: Optional[str] = Query(None, description="Admin only: one account's videos (all accounts when missing)"),
  user: dict = Depends(require_auth),
):
  """All my finished videos, renders AND downloads, in their current state (`ready`, `expired`,
  `evicted`, `deleted`). Thumbnails are signed URLs usable as-is in `<img>`, valid until `media_expires_at`."""
  if user_id and not user["is_admin"]:
    raise HTTPException(status_code=403, detail="Accès refusé.")
  target = (user_id or None) if user["is_admin"] else str(user["id"])

  policy = await load_policy()
  filters = {"kind": kind, "status": status, "pinned": pinned, "project_id": str(project_id) if project_id else None,
             "q": q, "created_after": created_after, "created_before": created_before}
  rows, total = await store.list_videos(target, filters, sort, order == "desc", limit, offset, policy.render_ttl_days)

  signer = _signer(user, policy)
  return {"total": total, "items": [video_item(row, signer, user) for row in rows], "media_expires_at": signer.expires_at}


@router.get("/{video_id}")
async def get_video(video_id: str, user: dict = Depends(require_auth)):
  policy = await load_policy()
  row = await _load(video_id, user, policy)
  signer = _signer(user, policy)

  item = video_item(row, signer, user)
  if row["kind"] != KIND_DOWNLOAD:  # the full render (scene, warnings), for "Edit" and "Regenerate"
    render = await montage_store.get_render(video_id)
    item["render"] = render_view(render, user["is_admin"], ttl_days=policy.render_ttl_days)
  item["media_expires_at"] = signer.expires_at
  return item


# ── Pinning ──────────────────────────────────────────────────────────────────

def _pin_state(video_id: str, pinned: bool, count: int, maximum: int) -> dict:
  return {"id": video_id, "pinned": pinned, "pinned_count": count, "pinned_max": maximum}


@router.put("/{video_id}/pin")
async def pin_video(video_id: str, user: dict = Depends(require_auth)):
  """Pin: the video never expires and is never evicted (it still counts toward the quota).
  Idempotent. `409 PIN_LIMIT_REACHED` beyond the maximum the admin set."""
  policy = await load_policy()
  row = await _load(video_id, user, policy, owner_only=True)
  _require_ready(row)

  try:
    await store.set_pinned(str(user["id"]), row["kind"], video_id, True, policy.max_pinned_videos)
  except store.PinLimitReached as e:
    raise api_error(409, PIN_LIMIT_REACHED, f"Tu as déjà {e.used} vidéos épinglées (maximum {e.limit}).",
                    action="Désépingle une vidéo pour en épingler une autre.", limit=e.limit, used=e.used)
  return _pin_state(video_id, True, await store.count_pinned(str(user["id"])), policy.max_pinned_videos)


@router.delete("/{video_id}/pin")
async def unpin_video(video_id: str, user: dict = Depends(require_auth)):
  policy = await load_policy()
  row = await _load(video_id, user, policy, owner_only=True)

  await store.set_pinned(str(user["id"]), row["kind"], video_id, False, policy.max_pinned_videos)
  return _pin_state(video_id, False, await store.count_pinned(str(user["id"])), policy.max_pinned_videos)


# ── Sharing (v2) ─────────────────────────────────────────────────────────────

@router.post("/{video_id}/share", status_code=201)
async def create_share(video_id: str, body: ShareRequest = ShareRequest(), user: dict = Depends(require_auth)):
  """Create the share link (`{APP_URL}/v/{token}`) and revoke the video's previous one: only one is
  active. Durations: `24h`, `48h` (default), `7d`, `until_file_expires`."""
  row = await _load(video_id, user, await load_policy(), owner_only=True)
  _require_ready(row)
  return share_view(await shares.create_share(str(user["id"]), row["kind"], video_id, body.duration))


@router.get("/{video_id}/share")
async def get_share(video_id: str, user: dict = Depends(require_auth)):
  """The video's active link, or `{"share": null}`."""
  await _load(video_id, user, await load_policy(), owner_only=True)
  return {"share": share_view(await shares.get_active_share(video_id))}


@router.delete("/{video_id}/share")
async def revoke_share(video_id: str, user: dict = Depends(require_auth)):
  """Revoke the active link (idempotent): it answers "invalid" at once."""
  await _load(video_id, user, await load_policy(), owner_only=True)
  return {"id": video_id, "revoked": await shares.revoke_share(video_id)}


# ── Playback, regeneration, file deletion ────────────────────────────────────

@router.post("/{video_id}/play-url")
async def get_play_url(video_id: str, user: dict = Depends(require_auth)):
  """A signed playback URL for `<video src>` (Range accepted), or for download (`&download=1`).

  Tied to THIS user and THIS video, valid for `storage_media_url_ttl_hours`; same mechanism for both kinds."""
  policy = await load_policy()
  row = await _load(video_id, user, policy)
  _require_ready(row)

  token_kind = media_tokens.KIND_JOB_FILE if row["kind"] == KIND_DOWNLOAD else media_tokens.KIND_RENDER_FILE
  token, expires_at = media_tokens.create_media_token(
    str(user["id"]), token_kind, video_id, policy.media_url_ttl_hours, user.get("token_version"))
  return media_tokens.media_url_response(file_url(row["kind"], video_id), token, expires_at)


@router.post("/{video_id}/regenerate", status_code=201)
async def regenerate(video_id: str, user: dict = Depends(require_auth)):
  """Relaunch a video whose file is gone (a render from its saved scene, a download with the same
  URL and extract). 409 if the file still exists."""
  row = await _load(video_id, user, await load_policy(), owner_only=True)
  if row["kind"] == KIND_DOWNLOAD:
    return await video_router.regenerate_job(video_id, user)
  return await montage_renders.regenerate_video(video_id, user)


@router.delete("/{video_id}/file")
async def delete_file(video_id: str, user: dict = Depends(require_auth)):
  """Delete the FILE (frees space): the video stays in the list (`deleted`) with its metadata and can be regenerated."""
  row = await _load(video_id, user, await load_policy(), owner_only=True)
  if row["kind"] == KIND_DOWNLOAD:
    return await video_router.delete_job_file(video_id, user)
  return await montage_renders.delete_video_file(video_id, user)
