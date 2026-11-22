"""Public page of a share link (`{APP_URL}/v/{token}` in the front): NO authentication, the opaque
token is enough (see videos/shares.py).

Two distinct failures, to be shown differently:
- `404 SHARE_LINK_INVALID`      the link is unknown, expired or revoked;
- `410 SHARE_VIDEO_UNAVAILABLE` the link is valid but the file is gone (expired, evicted or deleted),
                                with its `status` and the title.

The token only opens THIS video, to play (Range accepted) or download; it opens no other endpoint."""
import os
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from .. import montage_store
from ..file_serving import serve_video
from ..http_errors import api_error
from ..storage import paths, retention
from ..storage.settings import load_policy
from ..videos import shares, store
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
  video = await store.get_video(str(share["video_id"]), policy.render_ttl_days)
  state = (video or {}).get("file_state") or "deleted"
  if video is None or state != "available" or not os.path.isfile(_final_path(video)):
    # A file missing while the database says it is there is answered like an expired one.
    status = "expired" if state == "available" else FILE_STATE_TO_STATUS.get(state, "deleted")
    raise api_error(410, SHARE_VIDEO_UNAVAILABLE, "Cette vidéo n'est plus disponible.", status=status, title=(video or {}).get("title"))
  return share, video


@router.get("/{token}")
async def get_shared_video(token: str):
  """What the public page needs: title, duration, format, size, thumbnail, and this link's playback and download URLs."""
  share, video = await _resolve(token)
  base = f"/shared/{token}"
  # The link ends at its own deadline, or at the file's (`until_file_expires`); null = never.
  link_expires_at = share["expires_at"] if share["duration"] != "until_file_expires" else video["expires_at"]
  return {
    "status": "ready",
    "kind": video["kind"],
    "title": video.get("title"),
    "duration_seconds": video.get("duration_seconds"),
    "width": video.get("width"),
    "height": video.get("height"),
    "file_size_bytes": video.get("file_size_bytes"),
    "link_expires_at": link_expires_at,
    "thumbnail_url": f"{base}/thumbnail" if video.get("has_thumbnail") else video.get("remote_thumbnail_url"),
    "file_url": f"{base}/file",
    "download_url": f"{base}/download",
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
  render = await montage_store.get_render(str(video["id"])) if video["kind"] != KIND_DOWNLOAD else None
  path: Optional[str] = render.get("thumbnail_path") if render else None
  if not path or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible.")
  return FileResponse(path, media_type="image/jpeg")
