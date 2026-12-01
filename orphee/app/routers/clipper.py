import os
import uuid
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from .. import clipper_store, credit_costs, downloads, task_cancel, task_queue
from ..auth import require_auth
from ..clipper_task_handler import (
  EXTRACT_TRANSCRIBE_TASK_TYPE as CLIPPER_EXTRACT_TRANSCRIBE_TASK_TYPE,
  QUEUE_NAME as CLIPPER_QUEUE_NAME, RESTORE_ENTITY_TYPE, RESTORE_TASK_TYPE, TASK_TYPE as CLIPPER_TASK_TYPE,
)
from ..config import (
  CLIPPER_MAX_ANALYSIS_SECONDS, CLIPPER_TRANSCRIBE_DEFAULT, DOWNLOAD_MAX_FULL_SECONDS, YTDLP_PROXY_PLATFORMS,
)
from .. import media_tokens
from ..api_models import ApiModel
from ..videos import extras as video_extras
from ..db import get_db
from ..file_serving import serve_video
from ..media_access import authorize_file_request, missing_resource
from ..http_errors import api_error, http_error
from ..projects import service as projects
from ..projects.launch import launch_project
from ..storage import paths, retention
from ..storage.settings import load_policy
from ..services import yt_dlp
from ..services import budget
from ..services.clipper_errors import ClipperError, map_read_error
from ..services.clipper_pipeline import prepare_retry
from ..services.clipper_validation import resolve_analysis_range, resolve_audio_language
from ..services.platform import detect_platform, normalize_url
from ..clipper_views import FILES_EXPIRED_MESSAGE, FILES_PREPARING_MESSAGE, history_detail_view, history_list_item_view, source_view

router = APIRouter()


async def _with_fresh_files(source: dict) -> dict:
  """The worker and the cleaner run in other processes, so file state is read from the database, never
  from the in-memory cache."""
  fresh = await clipper_store.db_get_source(str(source.get("source_id") or source.get("id")))
  if fresh is None:
    return source
  return {**source, **{k: fresh.get(k) for k in ("purged_at", "purged_reason", "restore_requested_at", "proxy_path", "last_accessed_at")}}


def _raise(err: ClipperError) -> None:
  raise http_error(err)


# ── Schemas ──────────────────────────────────────────────────────────────────

class ProbeRequest(BaseModel):
  url: str


_THINKING_LEVELS = {"LOW", "MEDIUM", "HIGH"}


def _resolve_thinking_level(raw: Optional[str]) -> Optional[str]:
  """Overrides GEMINI_THINKING_LEVEL for one run (scripts/clipper_test.py --thinking-level).
  None keeps the server setting."""
  if raw is None:
    return None
  level = raw.strip().upper()
  if level not in _THINKING_LEVELS:
    raise HTTPException(status_code=400, detail=f"thinking_level doit être l'un de {sorted(_THINKING_LEVELS)}.")
  return level


class SourceCreateRequest(BaseModel):
  url: str
  start: Optional[float] = None  # seconds
  end: Optional[float] = None    # seconds
  audio_language: Optional[str] = None  # audio track code (see /probe), default: the original
  # false: Gemini only, no Whisper call; boundaries snap to silences instead of words. Subtitles asked
  # at render time are unaffected. Default: CLIPPER_TRANSCRIBE_DEFAULT.
  transcribe: bool = CLIPPER_TRANSCRIBE_DEFAULT
  thinking_level: Optional[str] = None  # LOW|MEDIUM|HIGH, default: the server's GEMINI_THINKING_LEVEL
  project_id: Optional[str] = None  # the project the analysis starts from (optional): it gets attached to it


class RetryRequest(BaseModel):
  steps: Optional[list[str]] = None  # subset of clipper_store.ALL_STEPS, default: resume at the first unfinished step
  force: bool = False                # required to replay Gemini or Whisper when a result exists (it costs again)
  thinking_level: Optional[str] = None  # LOW|MEDIUM|HIGH, default: the server's GEMINI_THINKING_LEVEL


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/probe")
async def probe_source(body: ProbeRequest, _user: dict = Depends(require_auth)):
  """Quick preview (title, duration, thumbnail, channel) before creating a source."""
  url = normalize_url(body.url)
  platform = detect_platform(url)

  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=platform in YTDLP_PROXY_PLATFORMS)
  except RuntimeError as e:
    print(f"[yt-dlp] lecture du lien impossible : {e}")
    _raise(map_read_error(str(e)))
    return  # pragma: no cover (_raise always raises)

  if info["is_live"]:
    _raise(ClipperError("SOURCE_UNSUPPORTED", "Les lives en cours ne sont pas pris en charge."))

  return {
    "title":            info["title"],
    "duration":         info["duration"],
    "thumbnail":        info["thumbnail"],
    "platform":         platform,
    "channel_name":     info["channel_name"],
    # Two tools, two limits: `requires_range` is the ANALYSIS's, `download_requires_range` the
    # download's (the very rule of POST /jobs/download).
    "requires_range":   bool(info["duration"] and info["duration"] > CLIPPER_MAX_ANALYSIS_SECONDS),
    "download_requires_range": downloads.needs_passage(platform, info["duration"], DOWNLOAD_MAX_FULL_SECONDS),
    "audio_tracks":     info["audio_tracks"],
  }


@router.get("/credits")
async def get_credits(user: dict = Depends(require_auth)):
  """The caller's credits. Never tokens or costs, even for an admin: those have their own routes."""
  credits = await clipper_store.db_get_quota_and_remaining(str(user["id"]))
  return {
    "quota":              credits["quota"],
    "bonus":               credits["bonus"],
    "remaining":           credits["remaining"],
    "analyses_this_period": credits["analyses_succeeded"],
    "credits_used_this_period": credits["credits_consumed"],
    "clips_generated":     credits["clips_generated"],
    "minutes_analyzed":    credits["minutes_analyzed"],
    "period_start":        credits["period_start"].isoformat(),
    "period_end":          credits["period_end"].isoformat(),
  }


def _insufficient_credits(cost: int, balance: int) -> HTTPException:
  return api_error(
    402, "INSUFFICIENT_CREDITS",
    f"Cette analyse coûte {cost} crédits et il t'en reste {balance}.",
    action="Choisis une plage plus courte, ou ajoute des crédits.", cost=cost, balance=balance)


@router.post("/sources", status_code=201)
async def create_source(
  body: SourceCreateRequest,
  user: dict = Depends(require_auth),
):
  """Creates a clipper source and starts the analysis in the background."""
  if "clipper" not in (user.get("features") or []):
    raise api_error(403, "CLIPPER_NOT_ENABLED", "Fonctionnalité clipper non activée pour ton compte.")

  thinking_level = _resolve_thinking_level(body.thinking_level)
  project = await launch_project(user, body.project_id)  # before any write (credit, row, task)

  user_id = str(user["id"])
  url = normalize_url(body.url)
  platform = detect_platform(url)

  active = await clipper_store.db_get_active_source_for_user(user_id)
  if active:
    raise api_error(409, "ANALYSIS_ALREADY_RUNNING", "Une analyse est déjà en cours, impossible d'en lancer une nouvelle.",
                    source_id=active["source_id"], status=active["status"])

  # Billing breaker and budget caps are checked BEFORE any write (credit, queue). They only affect new
  # launches, never analyses already running.
  try:
    await budget.assert_launch_allowed()
  except ClipperError as e:
    _raise(e)
    return  # pragma: no cover

  # Cheap refusal first, before reading the link: not even one minute can be paid. The exact check follows
  # the range, which sets the price.
  credits = await clipper_store.db_get_quota_and_remaining(user_id)
  per_minute = await credit_costs.cost_of("analysis")
  if credits["remaining"] < per_minute:
    raise _insufficient_credits(per_minute, credits["remaining"])

  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=platform in YTDLP_PROXY_PLATFORMS)
  except RuntimeError as e:
    print(f"[yt-dlp] lecture du lien impossible : {e}")
    _raise(map_read_error(str(e)))
    return  # pragma: no cover

  if info["is_live"]:
    _raise(ClipperError("SOURCE_UNSUPPORTED", "Les lives en cours ne sont pas pris en charge."))

  try:
    start_s, end_s = resolve_analysis_range(info["duration"], body.start, body.end)
  except ValueError as e:
    raise api_error(400, "RANGE_INVALID", str(e))
  except ClipperError as e:
    _raise(e)
    return  # pragma: no cover

  # The price of THIS analysis, fixed now and debited as is when it succeeds (never recomputed later).
  cost = credit_costs.analysis_credits(end_s - start_s, per_minute)
  if credits["remaining"] < cost:
    raise _insufficient_credits(cost, credits["remaining"])

  audio_language_used, audio_language_fallback = resolve_audio_language(
    body.audio_language, info["audio_tracks"],
  )

  await clipper_store.db_record_launch(user_id)

  source = await clipper_store.create_source(
    user_id=user_id, url=url, source_webpage_url=info["webpage_url"], platform=platform,
    title=info["title"], duration_seconds=info["duration"], thumbnail_url=info["thumbnail"],
    channel_id=info["channel_id"], channel_name=info["channel_name"],
    requested_start_seconds=start_s, requested_end_seconds=end_s,
    transcribe=body.transcribe, project_id=str(project["id"]) if project else None, analysis_credits=cost,
  )
  if project:
    await projects.attach_analysis(project, {**source, "id": source["source_id"], "channel_name": info["channel_name"], "thumbnail_url": info["thumbnail"]}, start_s, end_s)
  await clipper_store.update_source(
    source["source_id"],
    audio_language_requested=body.audio_language,
    audio_language_used=audio_language_used,
    audio_language_fallback=audio_language_fallback,
  )

  # The API only enqueues; the worker runs the analysis.
  await task_queue.enqueue_task(
    task_type=CLIPPER_TASK_TYPE, queue_name=CLIPPER_QUEUE_NAME, user_id=user_id,
    payload={
      "source_id": source["source_id"], "user_id": user_id, "url": url, "platform": platform,
      "requested_start": start_s, "requested_end": end_s, "channel_name": info["channel_name"],
      "video_title": info["title"], "audio_language": audio_language_used, "transcribe": body.transcribe,
      "thinking_level": thinking_level, "only_steps": None,
    },
    related_entity_type="clipper_source", related_entity_id=source["source_id"],
  )

  response = {
    "source_id":  source["source_id"],
    "status":     source["status"],
    "title":      source["title"],
    "created_at": source["created_at"],
    "error":      None,
  }
  if audio_language_fallback:
    response["warning"] = (
      f"Langue audio '{body.audio_language}' introuvable pour cette vidéo, "
      "repli sur la piste originale."
    )
  return response


@router.get("/sources/{source_id}")
async def get_source(source_id: str, user: dict = Depends(require_auth)):
  source = await clipper_store.db_get_source_json_safe(source_id)   # the worker only writes to the database
  if not source:
    raise HTTPException(status_code=404, detail="Source introuvable.")
  if str(source["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")

  source = await _with_fresh_files(source)
  await retention.touch_source(source_id)  # player or editor access: keeps the proxy and audio 48 h longer
  moments, rejected_moments = [], []
  if source["status"] == clipper_store.ANALYZED:
    moments = await clipper_store.db_get_moments(source_id)
    rejected_moments = await clipper_store.db_get_rejected_moments(source_id)

  step_history = await clipper_store.db_get_step_history(source_id) if user["is_admin"] else None
  task_status = await task_queue.get_latest_task_for_entity("clipper_source", source_id) if user["is_admin"] else None
  gemini_runs = await clipper_store.db_get_gemini_runs(source_id) if user["is_admin"] else None
  return await source_view(
    source, moments, is_admin=user["is_admin"], rejected_moments=rejected_moments, step_history=step_history,
    task_status=task_status, gemini_runs=gemini_runs, signer=await media_tokens.signer_for(user),
  )


class ProjectFromAnalysis(ApiModel):
  project_id: str
  created: bool


@router.post("/sources/{source_id}/project", response_model=ProjectFromAnalysis)
async def project_from_analysis(source_id: uuid.UUID, user: dict = Depends(require_auth)):
  """A `clips_ai` project around a kept analysis (one that has none): no new analysis, no credit.
  Calling it again answers the same project (`created: false`)."""
  source = await clipper_store.db_get_source(str(source_id))
  if not source or str(source["user_id"]) != str(user["id"]):
    raise api_error(404, "SOURCE_NOT_FOUND", "Analyse introuvable.")
  if source["status"] != clipper_store.ANALYZED:
    raise api_error(409, "SOURCE_NOT_ANALYZED", "Seule une analyse terminée peut devenir un projet.")
  try:
    project_id, created = await projects.project_for_analysis(user, source)
  except ClipperError as e:
    _raise(e)
  return {"project_id": project_id, "created": created}


class FilmstripOut(ApiModel):
  source_id: str
  image_url: str
  frame_width: int
  frame_height: int
  columns: int
  rows: int
  interval_seconds: float
  times: list[float]
  media_expires_at: datetime


@router.get("/sources/{source_id}/filmstrip", response_model=FilmstripOut)
async def get_filmstrip(source_id: uuid.UUID, user: dict = Depends(require_auth)):
  """Pictures of the analysed video at regular intervals, in ONE image (`columns` × `rows` tiles,
  left to right then top to bottom). `times[i]`: second of the SOURCE video shown by tile i.
  Taken from the local video with ffmpeg: free. `410` when the files expired (restore them first)."""
  source_id = str(source_id)
  source = await clipper_store.db_get_source(source_id)
  if not source or str(source["user_id"]) != str(user["id"]):
    raise api_error(404, "SOURCE_NOT_FOUND", "Analyse introuvable.")
  directory = paths.source_dir(source_id)
  description = video_extras.cached(directory)
  if description is None:
    video = source.get("proxy_path")
    if source.get("purged_at") is not None:
      raise api_error(410, "SOURCE_FILES_EXPIRED", FILES_EXPIRED_MESSAGE,
                      action="Prépare de nouveau la vidéo, puis redemande la pellicule.")
    if not video or not os.path.isfile(video):
      raise api_error(409, "SOURCE_NOT_READY", "La vidéo de cette analyse n'est pas encore prête.")
    seconds = float(source["requested_end_seconds"]) - float(source["requested_start_seconds"])
    try:
      description = await video_extras.build(source_id, video, directory, seconds)
    except RuntimeError as e:
      print(f"[filmstrip] source={source_id} : {e}")
      raise api_error(500, "FILMSTRIP_FAILED", "Impossible de préparer les images de cette vidéo.")
  start = float(source["requested_start_seconds"])
  signer = await media_tokens.signer_for(user)
  return {
    "source_id": source_id, "image_url": signer.filmstrip(source_id),
    **{k: description[k] for k in ("frame_width", "frame_height", "columns", "rows", "interval_seconds")},
    "times": [round(start + offset, 3) for offset in description["offsets"]],
    "media_expires_at": signer.expires_at,
  }


@router.get("/sources/{source_id}/filmstrip/image")
async def get_filmstrip_image(
  source_id: uuid.UUID, token: Optional[str] = None,
  credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)), conn=Depends(get_db),
):
  source = await clipper_store.db_get_source(str(source_id))
  if not source:
    raise missing_resource(token, media_tokens.KIND_FILMSTRIP, str(source_id), "Source introuvable.")
  await authorize_file_request(token, credentials, conn, media_tokens.KIND_FILMSTRIP, str(source_id), source["user_id"])
  image, _ = video_extras.paths_for(paths.source_dir(str(source_id)))
  if not os.path.isfile(image):
    raise HTTPException(status_code=404, detail="Pellicule indisponible.")
  return FileResponse(image, media_type="image/jpeg")


@router.get("/history")
async def get_history(
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  user_id: Optional[str] = Query(None, include_in_schema=False),
  clips: Optional[Literal["with", "without"]] = Query(None, description="Avec des clips rendus, ou sans aucun"),
  user: dict = Depends(require_auth),
):
  """Paginated history. Expired files never remove an analysis from it: data is never deleted."""
  if user_id is not None:
    raise api_error(400, "USER_ID_NOT_ALLOWED", "Cette route ne donne que tes propres analyses.",
                    action="Administration : GET /admin/clipper/users/{user_id}/sources.")
  target_user_id = str(user["id"])

  wanted = {"clips": clips} if clips else {}
  rows = await clipper_store.db_list_history(target_user_id, limit, offset, **wanted)
  total = await clipper_store.db_count_history(target_user_id, **wanted)
  signer = await media_tokens.signer_for(user)
  ttl = (await load_policy()).source_files_ttl_hours
  return {
    "total": total,
    "items": [history_list_item_view(r, is_admin=user["is_admin"], signer=signer, files_ttl_hours=ttl) for r in rows],
    "media_expires_at": signer.expires_at,
  }


@router.get("/history/{source_id}")
async def get_history_detail(source_id: str, user: dict = Depends(require_auth)):
  """Full detail of a past analysis: contents, transcript per extract and timestamped source link.
  Tokens, costs and reasons are for admins only.

  404, not 403, for another account's source, so that its existence is not revealed."""
  source = await clipper_store.db_get_source_json_safe(source_id)   # the worker only writes to the database
  if not source or str(source["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")

  source = await _with_fresh_files(source)
  await retention.touch_source(source_id)
  moments = await clipper_store.db_get_moments(source_id)
  rejected_moments = await clipper_store.db_get_rejected_moments(source_id)
  step_history = await clipper_store.db_get_step_history(source_id) if user["is_admin"] else None
  task_status = await task_queue.get_latest_task_for_entity("clipper_source", source_id) if user["is_admin"] else None
  gemini_runs = await clipper_store.db_get_gemini_runs(source_id) if user["is_admin"] else None
  return await history_detail_view(
    source, moments, is_admin=user["is_admin"], rejected_moments=rejected_moments, step_history=step_history,
    task_status=task_status, gemini_runs=gemini_runs, signer=await media_tokens.signer_for(user),
  )


@router.get("/moments/{moment_id}/thumbnail")
async def get_moment_thumbnail(
  moment_id: str, token: Optional[str] = None,
  credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)), conn=Depends(get_db),
):
  """A moment's thumbnail: a signed URL (the moments' `thumbnail_url`, usable in `<img>`) or a JWT.
  A wrong owner gets a 404 (not 403), like the history."""
  moment = await clipper_store.db_get_moment_with_owner(moment_id)
  if not moment:
    raise missing_resource(token, media_tokens.KIND_MOMENT_THUMBNAIL, moment_id, "Contenu introuvable.")
  await authorize_file_request(token, credentials, conn, media_tokens.KIND_MOMENT_THUMBNAIL, moment_id, moment["user_id"])

  path = moment.get("thumbnail_path")
  # Thumbnails outlive the videos (tiny, and rebuilding them would need a download): only a missing
  # file is a 404.
  if not path or not paths.is_under_storage(path) or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible (non générée).")
  return FileResponse(path, media_type="image/jpeg")


@router.post("/moments/{moment_id}/transcribe", status_code=202)
async def transcribe_moment(moment_id: str, user: dict = Depends(require_auth)):
  """Starts the Whisper transcription (original language) of THIS extract only, for subtitles,
  independently of the full transcription of the analysis. Always through the queue."""
  moment = await clipper_store.db_get_moment_with_owner(moment_id)
  if not moment or str(moment["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Contenu introuvable.")
  task_id = await task_queue.enqueue_task(
    task_type=CLIPPER_EXTRACT_TRANSCRIBE_TASK_TYPE, queue_name=CLIPPER_QUEUE_NAME, user_id=str(user["id"]),
    payload={"moment_id": moment_id},
    related_entity_type="clipper_moment", related_entity_id=moment_id,
  )
  return {"task_id": task_id, "moment_id": moment_id, "status": "queued"}


async def _owned_source(source_id: str, user: dict) -> dict:
  source = await clipper_store.db_get_source(source_id)
  if not source or str(source["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")
  return source


@router.post("/sources/{source_id}/proxy-url")
async def get_source_proxy_url(source_id: str, user: dict = Depends(require_auth)):
  """Signed URL of the 720p proxy, usable in `<video src>`: tied to this user and source, valid for
  `storage_media_url_ttl_hours` (6 h by default). The only endpoint that needs the JWT."""
  await _owned_source(source_id, user)
  policy = await load_policy()
  token, expires_at = media_tokens.create_media_token(
    str(user["id"]), media_tokens.KIND_SOURCE_PROXY, source_id, policy.media_url_ttl_hours, user.get("token_version"),
    user.get("session_id"))
  return media_tokens.media_url_response(f"/clipper/sources/{source_id}/proxy", token, expires_at)


@router.get("/sources/{source_id}/proxy")
async def get_source_proxy(source_id: str, request: Request, token: str = Query(..., min_length=1)):
  """The source's 720p proxy (player, reframing, trimming), through the signed URL of
  POST /sources/{id}/proxy-url; Range requests accepted (206). Each read keeps the file 48 h longer.
  Expired file: 409 SOURCE_FILES_EXPIRED, and the front calls POST /clipper/sources/{id}/prepare."""
  source = await clipper_store.db_get_source(source_id)
  if not source:
    raise missing_resource(token, media_tokens.KIND_SOURCE_PROXY, source_id, "Source introuvable.")
  media_tokens.authorize_media_token(
    token, media_tokens.KIND_SOURCE_PROXY, source_id, source["user_id"], await media_tokens.load_token_user(token))
  await retention.touch_source(source_id)
  path = source.get("proxy_path")
  if source.get("purged_at") is not None or not path or not paths.is_under_storage(path) or not os.path.isfile(path):
    raise HTTPException(status_code=409, detail={
      "code": "SOURCE_FILES_EXPIRED", "files_state": retention.source_files_state(source),
      "message": FILES_EXPIRED_MESSAGE, "action": "Appelle POST /clipper/sources/{id}/prepare pour préparer la vidéo.",
    })
  title = source.get("title") or "video"
  return serve_video(request, path, f"{title[:80]}_{source_id[:8]}_720p.mp4", inline=True, title=title)


@router.post("/sources/{source_id}/prepare", status_code=202)
async def prepare_source_files(source_id: str, user: dict = Depends(require_auth)):
  """Downloads again the video of a source whose files expired, through the queue, without calling the
  AI and at no cost. Idempotent: `ready` if the files are there, `preparing` if already under way,
  else the task is queued. Follow it with GET /tracking/source_files/{id}[/stream]."""
  source = await _owned_source(source_id, user)
  if source["status"] in clipper_store.ACTIVE_STATUSES:
    raise api_error(409, "ANALYSIS_IN_PROGRESS", "L'analyse de cette source est encore en cours.", status=source["status"])
  await retention.touch_source(source_id)
  state = retention.source_files_state(source)
  if state == "ready":
    return {"source_id": source_id, "files_state": "ready", "files_message": None}
  if state == "preparing":
    task = await task_queue.get_latest_task_for_entity(RESTORE_ENTITY_TYPE, source_id)
    if task is not None and task["status"] in ("queued", "leased", "running"):
      return {"source_id": source_id, "files_state": "preparing", "files_message": FILES_PREPARING_MESSAGE, "task_id": str(task["id"])}
    await retention.clear_restore_request(source_id)  # a request left without a live task is made again
  if not await retention.request_restore(source_id):
    return {"source_id": source_id, "files_state": "preparing", "files_message": FILES_PREPARING_MESSAGE}
  task_id = await task_queue.enqueue_task(
    task_type=RESTORE_TASK_TYPE, queue_name=CLIPPER_QUEUE_NAME, user_id=str(source["user_id"]),
    payload={"source_id": source_id}, related_entity_type=RESTORE_ENTITY_TYPE, related_entity_id=source_id,
  )
  return {"source_id": source_id, "files_state": "preparing", "files_message": FILES_PREPARING_MESSAGE, "task_id": task_id}


@router.post("/sources/{source_id}/retry")
async def retry_source(source_id: str, body: RetryRequest, user: dict = Depends(require_auth)):
  """Resumes a failed analysis (or an analysed one with warnings, to redo thumbnails or proxy) from the
  first unfinished step. Gemini and Whisper are never called again when their result exists, unless
  force=true is given for those steps."""
  await _owned_source(source_id, user)          # another account's analysis is a 404, not a 500
  thinking_level = _resolve_thinking_level(body.thinking_level)
  try:
    plan = await prepare_retry(source_id, str(user["id"]), body.steps, body.force, thinking_level)
  except ClipperError as e:
    _raise(e)
    return  # pragma: no cover

  # The task payload never keeps `resume`: a resume of this task reads the current state from the
  # database, not a snapshot.
  run_kwargs = plan["run_kwargs"]
  await task_queue.enqueue_task(
    task_type=CLIPPER_TASK_TYPE, queue_name=CLIPPER_QUEUE_NAME, user_id=str(user["id"]),
    payload={
      "source_id": run_kwargs["source_id"], "user_id": run_kwargs["user_id"], "url": run_kwargs["url"],
      "platform": run_kwargs["platform"], "requested_start": run_kwargs["requested_start"],
      "requested_end": run_kwargs["requested_end"], "channel_name": run_kwargs.get("channel_name"),
      "video_title": run_kwargs.get("video_title"), "audio_language": run_kwargs.get("audio_language"),
      "transcribe": run_kwargs.get("transcribe", True), "thinking_level": run_kwargs.get("thinking_level"),
      "only_steps": sorted(run_kwargs["only_steps"]) if run_kwargs.get("only_steps") else None,
    },
    related_entity_type="clipper_source", related_entity_id=source_id,
  )

  return {
    "source_id": source_id,
    "status": clipper_store.ANALYZING,
    "steps_to_run": plan["steps_to_run"],
    "new_cost_may_be_incurred": plan["new_cost_may_be_incurred"],
  }


@router.post("/sources/{source_id}/cancel")
async def cancel_source_analysis(source_id: str, user: dict = Depends(require_auth)):
  """Cancels an analysis in progress. The source and its data are never deleted, what was produced stays
  available for a retry, and no credit is consumed."""
  source = await clipper_store.db_get_source_json_safe(source_id)   # the worker only writes to the database
  if not source or str(source["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")
  if source["status"] not in clipper_store.ACTIVE_STATUSES:
    raise api_error(409, "ANALYSIS_NOT_ACTIVE", "Cette analyse n'est pas en cours.", status=source["status"])

  task = await task_queue.get_latest_task_for_entity("clipper_source", source_id)
  if task is None or task["status"] not in ("queued", "leased", "running"):
    raise api_error(409, "ANALYSIS_NOT_ACTIVE", "Aucune tâche en cours à annuler pour cette source.", status=source["status"])

  await task_cancel.cancel(str(task["id"]))
  return {"source_id": source_id, "detail": "Annulation demandée."}
