import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from .. import admin_settings, config, downloads, media_tokens, task_cancel, task_queue
from ..account import store as account_store
from ..api_models import ApiModel
from ..auth import require_auth
from ..http_errors import api_error, http_error
from ..file_serving import serve_video
from ..media_access import authorize_file_request, missing_resource
from ..projects.launch import launch_project
from ..storage import fsops, paths, retention
from ..videos import regeneration, shares
from ..videos.constants import (
  FILE_DELETION_FAILED, KIND_DOWNLOAD, SOURCE_URL_MISSING, VIDEO_FILE_ALREADY_REMOVED, VIDEO_FILE_PRESENT,
  VIDEO_NOT_FINISHED,
)
from ..db import get_db
from ..job_store import (
  DONE, ACTIVE_STATUSES, DownloadDurationReached, DownloadLimitReached, create_job, db_delete_job,
  db_get_job, db_insert_job,
  final_path,
)
from ..services import yt_dlp
from ..services.platform import detect_platform
from ..services.safe_links import MAX_LINK_LENGTH
from ..services.clipper_errors import map_read_error
from ..services.email import send_video_cancelled
from ..services.download_pipeline import full_limit_label

QUEUE_NAME = "video"
TASK_TYPE_DOWNLOAD = "video_download"

router = APIRouter()


# ── Schemas ──────────────────────────────────────────────────────────────────

class DownloadRequest(BaseModel):
  url: str
  start_time: Optional[str] = None
  duration: Optional[int] = None
  job_name: Optional[str] = None
  project_id: Optional[str] = None  # the project the download starts from (optional)
  # "audio" gives an MP3. A source without the asked height gives the best one below it.
  quality: Literal["1080p", "720p", "audio"] = downloads.DEFAULT_QUALITY


class DownloadJobOut(ApiModel):
  job_id: str
  status: str
  title: Optional[str] = None
  created_at: str
  error: Optional[str] = None
  requested_quality: str
  quality: Optional[str] = None      # the quality obtained, known once the file exists


async def max_active_downloads() -> int:
  return int(await admin_settings.get_effective("download_max_active_per_user", config.DOWNLOAD_MAX_ACTIVE_PER_USER))


def _make_job_title(job_name: Optional[str], fallback: str) -> str:
  raw = (job_name or "").strip() or fallback
  # Removes characters that would break a file name or an HTTP header (the title ends up in the file
  # name and in e-mails). Also applied to the fallback, which may come from the source video.
  return re.sub(r'[\r\n"/\\]', "", raw)[:100]


def _unreadable_link(error: Exception) -> HTTPException:
  print(f"[yt-dlp] lecture du lien impossible : {error}")
  return http_error(map_read_error(str(error)))


# ── Endpoints ─────────────────────────────────────────────────────────────────

_previews_running = 0                      # of this process: the public preview never takes every reading slot


@router.get("/preview")
async def preview_download(
  request: Request,
  url: str = Query(..., min_length=1, max_length=MAX_LINK_LENGTH),
):
  """Quick preview (title, duration, thumbnail) before a download.

  Public, without a JWT, so it is restricted: supported sites only, PREVIEW_LIMIT_PER_MINUTE calls
  per minute and address, and PREVIEW_CONCURRENCY reads at once (`429 RATE_LIMITED` for both)."""
  global _previews_running
  client = request.client.host if request.client else None
  if await account_store.hit_rate_limit(account_store.client_bucket("preview", client), config.PREVIEW_LIMIT_PER_MINUTE, 60):
    raise api_error(429, "RATE_LIMITED", "Trop de demandes. Réessaie dans un instant.")
  if _previews_running >= config.PREVIEW_CONCURRENCY:
    raise api_error(429, "RATE_LIMITED", "Beaucoup de demandes en ce moment. Réessaie dans un instant.")
  _previews_running += 1
  try:
    return await yt_dlp.get_video_info(url)
  except RuntimeError as e:
    raise _unreadable_link(e)
  finally:
    _previews_running -= 1


@router.post("/download", status_code=201, response_model=DownloadJobOut)
async def create_download_job(body: DownloadRequest, user: dict = Depends(require_auth)):
  """Creates a plain download job (the source video, no montage)."""
  return await _create_download(body, user, None)


async def _create_download(body: DownloadRequest, user: dict, previous_job_id: Optional[str],
                           inherited_project_id: Optional[str] = None) -> dict:
  """Shared with POST /{id}/regenerate, which sets `previous_job_id` and `inherited_project_id`
  (a regeneration stays in the original project)."""
  project = await launch_project(user, body.project_id)
  project_id = str(project["id"]) if project else inherited_project_id
  has_start = bool(body.start_time and body.start_time.strip())
  if has_start != (body.duration is not None):
    raise api_error(400, "PASSAGE_INCOMPLETE", "Indique à la fois le début et la durée du passage, ou aucun des deux.")
  start_seconds = downloads.passage_start(body.start_time) if has_start else None
  if has_start:
    if start_seconds is None or body.duration <= 0:
      raise api_error(400, downloads.PASSAGE_INVALID, "Ce passage n'est pas valide.",
                      action="Indique un début (HH:MM:SS) et une durée positive.")
    if body.duration > config.DOWNLOAD_MAX_FULL_SECONDS:
      raise api_error(400, downloads.PASSAGE_TOO_LONG, f"Un passage dure {full_limit_label()} au maximum.",
                      action="Choisis un passage plus court.", limit_seconds=config.DOWNLOAD_MAX_FULL_SECONDS)

  user_id = str(user["id"])

  try:
    info = await yt_dlp.get_video_info(body.url)
  except RuntimeError as e:
    raise _unreadable_link(e)

  source_duration = info.get("duration")
  if has_start and source_duration and start_seconds >= source_duration:
    raise api_error(
      400, downloads.PASSAGE_OUT_OF_RANGE,
      f"Le début du passage ({downloads.clock(start_seconds)}) dépasse la fin de la vidéo "
      f"({downloads.clock(source_duration)}).",
      action="Choisis un début avant la fin de la vidéo.", source_duration_seconds=source_duration)
  # A passage is required unless the video is known to be short enough: an unknown duration (live,
  # or an extractor without it) could mean an unlimited download. Except on Instagram, where the
  # whole video is then taken within the limits of _within_limits.
  platform = detect_platform(body.url)
  if not has_start and downloads.needs_passage(platform, source_duration, config.DOWNLOAD_MAX_FULL_SECONDS):
    raise api_error(
      400, "RANGE_REQUIRED", f"Cette vidéo dépasse {full_limit_label()}, ou sa durée est inconnue.",
      action="Indique un début et une durée.")
  unknown_duration = not has_start and not source_duration

  now = datetime.now(ZoneInfo("Europe/Paris"))
  fallback_slug = info.get("title") or f"download-{user['username']}-{now.strftime('%Y-%m-%d-%Hh%M')}"
  slug = _make_job_title(body.job_name, fallback_slug)

  job = create_job(user_id=user_id, title=slug)
  try:
    await db_insert_job(job["job_id"], user_id, slug, body.url, body.start_time, body.duration, previous_job_id,
                        project_id, info.get("thumbnail"),
                        requested_quality=body.quality, max_active=await max_active_downloads(),
                        source_title=info.get("title"), source_channel=info.get("channel"),
                        counted_seconds=downloads.counted_seconds(
                          body.duration, start_seconds, source_duration, config.DOWNLOAD_MAX_FULL_SECONDS),
                        max_total_seconds=config.DOWNLOAD_MAX_TOTAL_SECONDS)
  except DownloadDurationReached as e:
    fsops.delete_quietly(paths.job_dir(user_id, job["job_id"]), "téléchargement refusé : durée totale atteinte")
    raise api_error(
      409, downloads.DOWNLOAD_TOTAL_DURATION_REACHED,
      f"Tes téléchargements en cours ou en attente totalisent {downloads.clock(e.active)} : avec celui-ci "
      f"({downloads.clock(e.requested)}), ils dépasseraient {downloads.clock(e.limit)}.",
      action="Attends la fin de l'un d'eux, ou annule-en un.",
      limit_seconds=e.limit, active_seconds=e.active, requested_seconds=e.requested)
  except DownloadLimitReached as e:
    fsops.delete_quietly(paths.job_dir(user_id, job["job_id"]), "téléchargement refusé : limite atteinte")
    raise api_error(
      409, downloads.DOWNLOAD_LIMIT_REACHED,
      f"Tu as déjà {e.active} téléchargements en cours ou en attente (maximum {e.limit}).",
      action="Attends la fin de l'un d'eux, ou annule-en un.", limit=e.limit, active=e.active)

  # Run by the worker through the queue, with its own resource slot and the same proxy circuit breaker
  # as the clipper.
  await task_queue.enqueue_task(
    task_type=TASK_TYPE_DOWNLOAD, queue_name=QUEUE_NAME, user_id=user_id,
    payload={
      "job_id": job["job_id"], "user_id": user_id,
      "url": body.url, "start_time": body.start_time, "duration": body.duration,
      "source_duration": source_duration, "quality": body.quality, "unknown_duration": unknown_duration,
    },
    related_entity_type="video_job", related_entity_id=job["job_id"],
  )

  return {
    "job_id":     job["job_id"],
    "status":     job["status"],
    "title":      job["title"],
    "created_at": job["created_at"],
    "error":      job["error"],
    "requested_quality": body.quality,
    "quality":    None,
  }


@router.get("/last")
async def get_last_job(
  user: dict = Depends(require_auth),
  conn = Depends(get_db),
):
  """The caller's latest job."""
  async with conn.cursor() as cur:
    await cur.execute(
      """
      SELECT id, title, status, created_at, updated_at, error
      FROM orphee_jobs
      WHERE user_id = %s
      ORDER BY created_at DESC
      LIMIT 1
      """,
      (str(user["id"]),),
    )
    job = await cur.fetchone()

  if not job:
    raise HTTPException(status_code=404, detail="Aucun job trouvé.")

  return {
    "job_id":     str(job["id"]),
    "title":      job["title"],
    "status":     job["status"],
    "created_at": job["created_at"],
    "updated_at": job["updated_at"],
  }


@router.get("/{job_id}/download")
async def download_job(
  job_id: str,
  request: Request,
  token: Optional[str] = None,
  download: bool = False,
  credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
  conn = Depends(get_db),
):
  """Serves the final file of a finished download, Range requests accepted.

  With a signed URL (`?token=`, from `POST /videos/{id}/play-url`) it plays inline (`&download=1`
  forces a download); with a JWT it downloads."""
  job = await db_get_job(job_id)
  if not job:
    raise missing_resource(token, media_tokens.KIND_JOB_FILE, job_id, "Job introuvable.")
  by_token = await authorize_file_request(token, credentials, conn, media_tokens.KIND_JOB_FILE, job_id, job["user_id"])
  if job["status"] != DONE:
    raise api_error(409, VIDEO_NOT_FINISHED, "La vidéo n'est pas encore prête.", status=job["status"])

  _assert_job_file_available(job)
  user_id = str(job["user_id"])
  path = final_path(user_id, job_id)
  if not os.path.exists(path):
    raise HTTPException(status_code=404, detail="Fichier final.mp4 introuvable sur le disque.")
  if not media_tokens.is_admin_view(token):       # an administrator's reading is not the owner's
    await retention.touch_job_download(job_id)  # reading the file protects it from expiry

  return serve_video(request, path, f"{job['title']}_{job_id[:8]}.mp4", inline=by_token and not download, title=job["title"])


JOB_FILE_EXPIRED = "VIDEO_FILE_EXPIRED"


def _assert_job_file_available(job: dict) -> None:
  """410 with the "regenerate" action when the FILE expired or was removed; the row still exists.
  Same contract as renders."""
  state = job.get("file_state") or "available"
  if state != "available":
    raise HTTPException(status_code=410, detail={
      "code": JOB_FILE_EXPIRED, "file_status": state,
      "message": "Cette vidéo n'est plus sur le serveur (expirée ou retirée pour faire de la place).",
      "action": f"Régénère-la : POST /videos/{job['id']}/regenerate.",
    })


@router.post("/{job_id}/regenerate", status_code=201)
async def regenerate_job(job_id: str, user: dict = Depends(require_auth)):
  """Runs again a download whose file expired, with the same URL and passage. 409 if the file is still
  there, `REGENERATION_IN_PROGRESS`, or `VIDEO_REPLACED` (already regenerated)."""
  job = await db_get_job(job_id)
  if not job or str(job["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Job introuvable.")
  if job["status"] != DONE:
    raise api_error(409, VIDEO_NOT_FINISHED, "Seul un téléchargement terminé peut être régénéré.", status=job["status"])
  if (job.get("file_state") or "available") == "available":
    raise api_error(409, VIDEO_FILE_PRESENT, "Cette vidéo est toujours sur le serveur : télécharge-la.")
  if not job.get("source_url"):
    raise api_error(409, SOURCE_URL_MISSING, "L'adresse d'origine de cette vidéo n'a pas été conservée.",
                    action="Relance un téléchargement depuis son lien.")
  body = DownloadRequest(url=job["source_url"], start_time=job.get("dl_start_time"), duration=job.get("dl_duration"),
                         job_name=job.get("title"),
                         # Downloads made before qualities existed were capped at 720p.
                         quality=job.get("requested_quality") or downloads.QUALITY_720P)
  async with regeneration.exclusive(KIND_DOWNLOAD, job_id, str(user["id"])):
    return await _create_download(body, user, job_id, str(job["project_id"]) if job.get("project_id") else None)


@router.delete("/{job_id}/file")
async def delete_job_file(job_id: str, user: dict = Depends(require_auth)):
  """Deletes the FILE of one of my downloads to free space: the video stays listed (`deleted`) and can
  be regenerated."""
  job = await db_get_job(job_id)
  if not job or str(job["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Job introuvable.")
  if job["status"] != DONE:
    raise api_error(409, VIDEO_NOT_FINISHED, "Seul un téléchargement terminé a un fichier à supprimer.", status=job["status"])
  if (job.get("file_state") or "available") != "available":
    raise api_error(409, VIDEO_FILE_ALREADY_REMOVED, "Le fichier de cette vidéo n'est déjà plus sur le serveur.",
                    file_status=job["file_state"])
  result = await retention.purge_job_files([job], "user_deleted", "deleted")
  if result.failures:
    raise api_error(500, FILE_DELETION_FAILED, "Le fichier n'a pas pu être supprimé, réessaie.")
  return {"id": job_id, "file_status": "deleted", "freed_bytes": result.freed_bytes,
          "detail": "Fichier supprimé ; la vidéo reste dans ton historique et peut être régénérée."}


@router.delete("/{job_id}")
async def delete_job(job_id: str, user: dict = Depends(require_auth)):
  """Deletes one of my jobs (active or finished), or cancels its active task. Another account's job is
  a 404, administrators included (see DELETE /admin/users/{user_id}/jobs/{job_id})."""
  db_job = await db_get_job(job_id)
  if not db_job or str(db_job["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Job introuvable.")
  return await cancel_or_delete_job(job_id, db_job, by_admin=False)


async def cancel_or_delete_job(job_id: str, db_job: dict, by_admin: bool) -> dict:
  """The work itself, once access is checked. `by_admin`: the owner is told by mail when a
  download still under way is stopped."""
  # A worker runs the download, so touching its files here would race with it. While a worker holds
  # the task it is only flagged: the worker stops yt-dlp, cleans up and marks the job cancelled. A task
  # still queued is cancelled at once (task_cancel). The row stays so that tracking shows "cancelled".
  active_task = await task_queue.get_latest_task_for_entity("video_job", job_id)
  if active_task is not None and active_task["status"] in ("queued", "leased", "running"):
    newly_requested = await task_cancel.cancel(str(active_task["id"]))
    if by_admin and newly_requested:      # one mail per cancellation, however often it is asked
      await send_video_cancelled(str(db_job["user_id"]), job_id, db_job.get("title") or job_id)
    return {"detail": "Annulation demandée."}

  if db_job.get("status") == DONE:      # else the videos this one replaced would come back to the Library
    owner = str(db_job["user_id"])
    others = [m for m in await regeneration.family(KIND_DOWNLOAD, job_id, owner) if m["id"] != str(job_id)]
    await _remove_family(owner, others)
  fsops.delete_quietly(paths.job_dir(db_job["user_id"], job_id), "job supprimé")
  # Unfinished, with no task left. Not if a cancellation was asked: it has had its mail, and the
  # worker may not have written the job's new status yet.
  already_cancelled = bool(active_task and active_task.get("cancel_requested"))
  if by_admin and db_job.get("status") in ACTIVE_STATUSES and not already_cancelled:
    await send_video_cancelled(str(db_job["user_id"]), job_id, db_job.get("title") or job_id)
  await db_delete_job(job_id)
  return {"detail": "Job supprimé."}


async def _remove_family(user_id: str, members: list[dict]) -> None:
  """With a download about to be deleted, the rest of its family leaves the Library too: files
  freed, share links cut, regenerations under way stopped."""
  if not members:
    return
  await regeneration.cancel_pending(KIND_DOWNLOAD, members)
  done = [m for m in members if m["status"] == DONE]
  rows = [{"id": m["id"], "user_id": user_id} for m in done if m["file_state"] == "available"]
  if rows and (await retention.purge_job_files(rows, "user_deleted", "deleted")).failures:
    raise api_error(500, FILE_DELETION_FAILED, "Le fichier n'a pas pu être supprimé, réessaie.")
  for member in done:
    await shares.revoke_share(member["id"])
  await regeneration.mark_removed(KIND_DOWNLOAD, [m["id"] for m in done])


# ── Thumbnail ─────────────────────────────────────────────────────────────────


@router.get("/{job_id}/thumbnail")
async def get_job_thumbnail(
  job_id: str,
  token: Optional[str] = None,
  credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
  conn = Depends(get_db),
):
  """A download's picture: the signed `thumbnail_url` of the library, or a JWT."""
  job = await db_get_job(job_id)
  if not job:
    raise missing_resource(token, media_tokens.KIND_JOB_THUMBNAIL, job_id, "Job introuvable.")
  await authorize_file_request(token, credentials, conn, media_tokens.KIND_JOB_THUMBNAIL, job_id, job["user_id"])
  path = paths.job_thumbnail_path(job["user_id"], job_id)
  if not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible.")
  return FileResponse(path, media_type="image/jpeg")
