"""Unified "My videos": renders (`kind` = render) and plain downloads (`kind` = download) in ONE list
with filters and sorting, pinning, share links v2 and a signed playback URL. A link's public page
lives in routers/shared.py.

Access: the owner only, administrators included (they read others through routers/admin_user_content.py).
Another account's video is a 404. Responses never carry AI costs or tokens."""
import uuid
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import media_tokens, montage_store
from ..api_models import ApiModel
from ..auth import require_auth
from ..http_errors import api_error
from ..montage.views import render_view
from ..storage.settings import Policy, load_policy
from ..videos import regeneration, shares, store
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


async def _load(video_id: str, user: dict, policy: Policy) -> dict:
  """The CALLER's video (unified row), else 404 — administrators included."""
  try:
    uuid.UUID(video_id)
  except ValueError:
    raise _not_found()

  row = await store.get_video(video_id, policy)
  if row is None or str(row["user_id"]) != str(user["id"]):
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
  created_after: Optional[datetime] = Query(None, description="`created_at` at or after (the original's)"),
  created_before: Optional[datetime] = Query(None, description="`created_at` strictly before"),
  origin: Optional[Literal["clip", "montage", "download"]] = Query(None, description="Where the video comes from"),
  shared: Optional[bool] = Query(None, description="With an active share link, or without"),
  sort: Literal["created_at", "finished_at", "title", "duration", "size", "expires_at"] = Query("created_at"),
  order: Literal["asc", "desc"] = Query("desc"),
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  user_id: Optional[str] = Query(None, include_in_schema=False),
  user: dict = Depends(require_auth),
):
  """MY finished videos (administrators too), renders AND downloads, in their current state (`ready`, `expired`,
  `evicted`, `deleted`). Thumbnails are signed URLs usable as-is in `<img>`, valid until `media_expires_at`.

  `counts` (`all`, `clip`, `montage`, `download`, `pinned`, `shared`): over the WHOLE library, only
  `created_after` / `created_before` applying; `total` counts what ALL the filters keep. Both dates
  compare `created_at`, which a regeneration does not change.

  `expires_at`: when this file will be removed, with the duration of its kind (downloads 48 h by default, clips
  and montages 30 days; null if pinned or already gone). A `share.expires_at` is never later than the file's."""
  if user_id is not None:
    # Refused rather than ignored: a caller must never believe it is reading another account.
    raise api_error(400, "USER_ID_NOT_ALLOWED", "Cette route ne donne que tes propres vidéos.",
                    action="Administration : GET /admin/users/{user_id}/videos.")
  target = str(user["id"])

  policy = await load_policy()
  filters = {"kind": kind, "status": status, "pinned": pinned, "project_id": str(project_id) if project_id else None,
             "q": q, "created_after": created_after, "created_before": created_before, "origin": origin, "shared": shared}
  rows, total = await store.list_videos(target, filters, sort, order == "desc", limit, offset, policy)
  counts = await store.library_counts(target, filters, policy)

  signer = _signer(user, policy)
  return {"total": total, "counts": counts, "items": [video_item(row, signer, user) for row in rows],
          "media_expires_at": signer.expires_at}


@router.get("/{video_id}")
async def get_video(video_id: str, user: dict = Depends(require_auth)):
  policy = await load_policy()
  row = await _load(video_id, user, policy)
  signer = _signer(user, policy)

  item = video_item(row, signer, user)
  if row["kind"] != KIND_DOWNLOAD:  # the full render (scene, warnings), for "Edit" and "Regenerate"
    render = await montage_store.get_render(video_id)
    item["render"] = render_view(render, user["is_admin"], ttl_days=policy.render_ttl_days)
    if item["render"].get("video"):
      item["render"]["video"]["can_regenerate"] = item["can_regenerate"]
  item["media_expires_at"] = signer.expires_at
  return item


# ── Pinning ──────────────────────────────────────────────────────────────────

def _pin_state(video_id: str, pinned: bool, count: int, maximum: int) -> dict:
  return {"id": video_id, "pinned": pinned, "pinned_count": count, "pinned_max": maximum}


@router.put("/{video_id}/pin")
async def pin_video(video_id: str, user: dict = Depends(require_auth)):
  """Pin: the video never expires (it still counts toward the quota, which may evict it like any other, oldest first).
  Idempotent. `409 PIN_LIMIT_REACHED` beyond the maximum the admin set."""
  policy = await load_policy()
  row = await _load(video_id, user, policy)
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
  row = await _load(video_id, user, policy)

  await store.set_pinned(str(user["id"]), row["kind"], video_id, False, policy.max_pinned_videos)
  return _pin_state(video_id, False, await store.count_pinned(str(user["id"])), policy.max_pinned_videos)


# ── Sharing (v2) ─────────────────────────────────────────────────────────────

@router.post("/{video_id}/share", status_code=201)
async def create_share(video_id: str, body: ShareRequest = ShareRequest(), user: dict = Depends(require_auth)):
  """Create the share link (`{APP_URL}/v/{token}`) and revoke the video's previous one: only one is
  active. Durations: `24h`, `48h` (default), `7d`, `until_file_expires`. The `expires_at` returned is the link's end
  or the file's, whichever comes first (null: pinned video with `until_file_expires`)."""
  row = await _load(video_id, user, await load_policy())
  _require_ready(row)
  return share_view(await shares.create_share(str(user["id"]), row["kind"], video_id, body.duration), row)


@router.get("/{video_id}/share")
async def get_share(video_id: str, user: dict = Depends(require_auth)):
  """The video's active link, or `{"share": null}`."""
  row = await _load(video_id, user, await load_policy())
  return {"share": share_view(await shares.get_active_share(video_id), row)}


@router.delete("/{video_id}/share")
async def revoke_share(video_id: str, user: dict = Depends(require_auth)):
  """Revoke the active link (idempotent): it answers "invalid" at once."""
  await _load(video_id, user, await load_policy())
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
    str(user["id"]), token_kind, video_id, policy.media_url_ttl_hours, user.get("token_version"), user.get("session_id"))
  return media_tokens.media_url_response(file_url(row["kind"], video_id), token, expires_at)


@router.post("/{video_id}/regenerate", status_code=201)
async def regenerate(video_id: str, user: dict = Depends(require_auth)):
  """Relaunch a video whose file is gone (a render from its saved scene, a download with the same
  URL and extract). 409 if the file still exists, `REGENERATION_IN_PROGRESS` while one is queued or
  running (`regeneration_id`, null while it is being requested), `VIDEO_REPLACED` if this video was
  already regenerated (`regenerated_id`). Once ready, the new video takes this one's line in the
  Library, at the original's date."""
  row = await _load(video_id, user, await load_policy())
  if row["kind"] == KIND_DOWNLOAD:
    return await video_router.regenerate_job(video_id, user)
  return await montage_renders.regenerate_video(video_id, user)


class VideoRemoved(ApiModel):
  id: str
  removed: bool
  freed_bytes: int


@router.delete("/{video_id}", response_model=VideoRemoved)
async def remove_video(video_id: str, user: dict = Depends(require_auth)):
  """Takes the video OUT of the Library: its file is deleted and its share link stops working. It
  cannot be undone (use `/{id}/file` to only free the space and keep the line). The videos it had
  replaced go with it, and a regeneration under way is cancelled. `409 VIDEO_REPLACED` on a video
  already replaced (`regenerated_id`): removing the old identifier never removes the new one."""
  row = await _load(video_id, user, await load_policy())
  if row["current_id"] != row["id"]:
    raise regeneration.replaced_error(str(row["current_id"]))
  kind = row["kind"]
  members = await regeneration.family(kind, video_id, str(user["id"]))
  await regeneration.cancel_pending(kind, members)
  # The line itself last: if a file cannot be deleted, it stays listed and the request can be repeated.
  done = sorted((m for m in members if m["status"] == "done" and m["removed_at"] is None), key=lambda m: m["is_current"])
  delete = video_router.delete_job_file if kind == KIND_DOWNLOAD else montage_renders.delete_video_file
  freed = 0
  for member in done:
    if (member["file_state"] or "available") == "available":
      freed += (await delete(member["id"], user)).get("freed_bytes") or 0
    await shares.revoke_share(member["id"])
  await regeneration.mark_removed(kind, [m["id"] for m in done])
  return {"id": video_id, "removed": True, "freed_bytes": freed}


@router.delete("/{video_id}/file")
async def delete_file(video_id: str, user: dict = Depends(require_auth)):
  """Delete the FILE (frees space): the video stays in the list (`deleted`) with its metadata and can be regenerated."""
  row = await _load(video_id, user, await load_policy())
  if row["kind"] == KIND_DOWNLOAD:
    return await video_router.delete_job_file(video_id, user)
  return await montage_renders.delete_video_file(video_id, user)
