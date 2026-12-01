"""Public page of a share link (`{APP_URL}/v/{token}` in the front): NO authentication, the opaque
token is enough (see videos/shares.py).

Two distinct failures, to be shown differently:
- `404 SHARE_LINK_INVALID`      the link is unknown, expired or revoked;
- `410 SHARE_VIDEO_UNAVAILABLE` the link is valid but the file is gone (expired, evicted or deleted),
                                with its `status` and the title.

The token only opens THIS video, to play (Range accepted) or download; it opens no other endpoint."""
import os
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from .. import montage_store, pg
from ..api_models import ApiModel
from ..auth import optional_user
from ..downloads import media_type
from ..file_serving import serve_video
from ..http_errors import api_error
from ..storage import paths, retention
from ..storage.settings import load_policy
from ..videos import shares, store
from ..videos.views import announced_expiry, publication_view
from ..videos.constants import FILE_STATE_TO_STATUS, KIND_DOWNLOAD, SHARE_LINK_INVALID, SHARE_VIDEO_UNAVAILABLE

router = APIRouter()

FILENAME_TITLE_MAX = 100


def _final_path(video: dict) -> str:
  if video["kind"] == KIND_DOWNLOAD:
    return paths.job_final_path(video["user_id"], video["id"])
  return paths.render_final_path(video["id"])


async def _resolve(token: str) -> tuple[dict, dict]:
  """(link, video) for a valid token AND an available video; otherwise the matching error."""
  share = await shares.find_valid_share(token)
  if share is None:
    raise api_error(404, SHARE_LINK_INVALID, "Ce lien de partage n'est plus valable (expiré ou révoqué).")

  policy = await load_policy()
  video = await store.get_video(str(share["video_id"]), policy)
  state = (video or {}).get("file_state") or "deleted"
  if video is None or state != "available" or not os.path.isfile(_final_path(video)):
    # A file missing while the database says it is there is answered like an expired one.
    status = "expired" if state == "available" else FILE_STATE_TO_STATUS.get(state, "deleted")
    raise api_error(410, SHARE_VIDEO_UNAVAILABLE, "Cette vidéo n'est plus disponible.", status=status, title=(video or {}).get("title"))
  return share, video


class SharedPublication(ApiModel):
  title: Optional[str] = None
  description: str
  hashtags: list[str]
  description_with_hashtags: str


class SharedVideoOut(ApiModel):
  status: str
  kind: str
  title: Optional[str] = None
  thumbnail_url: Optional[str] = None
  file_url: str
  download_url: str
  link_expires_at: Optional[datetime] = None
  owner_username: Optional[str] = None
  is_owner: bool
  publication: Optional[SharedPublication] = None


def public_username(username: Optional[str]) -> Optional[str]:
  """The identifier shown on a public page — nothing when it is an e-mail address."""
  if not username or re.search(r"[^@\s]@[^@\s]+\.[^@\s]+", username):
    return None
  return username


def public_publication(video: dict) -> Optional[dict]:
  full = publication_view(video)
  return {k: full[k] for k in ("title", "description", "hashtags", "description_with_hashtags")} if full else None


@router.get("/{token}", response_model=SharedVideoOut)
async def get_shared_video(token: str, request: Request):
  """What the public page needs: title, duration, format, size, thumbnail, and this link's playback and download URLs."""
  share, video = await _resolve(token)
  viewer = await optional_user(request.headers.get("authorization"))
  owner = await pg.fetch_one("SELECT username FROM orphee_users WHERE id = %s", (video["user_id"],))
  base = f"/shared/{token}"
  # The link ends at its own deadline or at the file's, whichever comes first; null = never.
  link_expires_at = announced_expiry(share["expires_at"], video)
  return {
    "status": "ready",
    "kind": video["kind"],
    "media_type": media_type(video.get("quality") or video.get("requested_quality")),
    "quality": video.get("quality"),
    "title": video.get("title"),
    "duration_seconds": video.get("duration_seconds"),
    "width": video.get("width"),
    "height": video.get("height"),
    "file_size_bytes": video.get("file_size_bytes"),
    "link_expires_at": link_expires_at,
    "thumbnail_url": f"{base}/thumbnail" if video.get("has_thumbnail") else video.get("remote_thumbnail_url"),
    "file_url": f"{base}/file",
    "download_url": f"{base}/download",
    "owner_username": public_username((owner or {}).get("username")),
    "is_owner": viewer is not None and str(viewer["id"]) == str(video["user_id"]),
    "publication": public_publication(video),
  }


async def _serve(token: str, request: Request, inline: bool):
  _, video = await _resolve(token)
  touch = retention.touch_job_download if video["kind"] == KIND_DOWNLOAD else retention.touch_render_download
  await touch(str(video["id"]))  # reading keeps the file from expiring

  title = video.get("title") or "video"
  filename = f"{title[:FILENAME_TITLE_MAX]}_{str(video['id'])[:8]}.mp4"
  return serve_video(request, _final_path(video), filename, inline=inline, title=title)


@router.get("/{token}/file")
async def get_shared_file(token: str, request: Request):
  """Playback in `<video src>`: inline MP4, `Range` requests accepted (206)."""
  return await _serve(token, request, inline=True)


@router.get("/{token}/download")
async def download_shared_file(token: str, request: Request):
  """The same file, forced download (`Content-Disposition: attachment`)."""
  return await _serve(token, request, inline=False)


@router.get("/{token}/thumbnail")
async def get_shared_thumbnail(token: str):
  _, video = await _resolve(token)
  if video["kind"] == KIND_DOWNLOAD:
    picture = paths.job_thumbnail_path(video["user_id"], video["id"])
    if not os.path.isfile(picture):
      raise HTTPException(status_code=404, detail="Miniature indisponible.")
    return FileResponse(picture, media_type="image/jpeg")
  render = await montage_store.get_render(str(video["id"])) if video["kind"] != KIND_DOWNLOAD else None
  path: Optional[str] = render.get("thumbnail_path") if render else None
  if not path or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible.")
  return FileResponse(path, media_type="image/jpeg")
