import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from .. import clipper_store, task_queue
from ..auth import require_auth
from ..clipper_task_handler import (
  EXTRACT_TRANSCRIBE_TASK_TYPE as CLIPPER_EXTRACT_TRANSCRIBE_TASK_TYPE,
  QUEUE_NAME as CLIPPER_QUEUE_NAME, RESTORE_ENTITY_TYPE, RESTORE_TASK_TYPE, TASK_TYPE as CLIPPER_TASK_TYPE,
)
from ..config import CLIPPER_MAX_ANALYSIS_SECONDS, CLIPPER_TRANSCRIBE_DEFAULT, YTDLP_PROXY_PLATFORMS
from .. import media_tokens
from ..db import get_db
from ..file_serving import serve_video
from ..media_access import authorize_file_request
from ..http_errors import http_error
from ..projects import service as projects
from ..projects.launch import launch_project
from ..storage import paths, retention
from ..storage.settings import load_policy
from ..services import yt_dlp
from ..services import budget
from ..services.clipper_errors import ClipperError
from ..services.clipper_pipeline import prepare_retry
from ..services.clipper_validation import resolve_analysis_range, resolve_audio_language
from ..services.platform import detect_platform, normalize_url, timestamped_link
from ..services.moment_texts import effective_texts
from ..services.pricing import estimate_verify_cost

router = APIRouter()


FILES_PREPARING_MESSAGE = "Préparation de la vidéo..."
FILES_EXPIRED_MESSAGE = "La vidéo n'est plus gardée sur le serveur : elle sera préparée à nouveau à ta prochaine ouverture."


def _files_view(row: dict) -> dict:
  state = retention.source_files_state(row)
  return {
    "files_available": state == "ready",
    "files_state": state,
    "files_message": {"preparing": FILES_PREPARING_MESSAGE, "expired": FILES_EXPIRED_MESSAGE}.get(state),
  }


async def _with_fresh_files(source: dict) -> dict:
  """L'API ne reçoit plus les mises à jour du worker/nettoyeur dans sa
  mémoire : l'état des fichiers est relu en base (jamais le cache)."""
  fresh = await clipper_store.db_get_source(str(source.get("source_id") or source.get("id")))
  if fresh is None:
    return source
  return {**source, **{k: fresh.get(k) for k in ("purged_at", "purged_reason", "restore_requested_at", "proxy_path", "last_accessed_at")}}


def _raise(err: ClipperError) -> None:
  raise http_error(err)


# ── Schémas ──────────────────────────────────────────────────────────────────

class ProbeRequest(BaseModel):
  url: str


_THINKING_LEVELS = {"LOW", "MEDIUM", "HIGH"}


def _resolve_thinking_level(raw: Optional[str]) -> Optional[str]:
  """Surcharge GEMINI_THINKING_LEVEL pour un run donné (brief variabilité,
  suite, 2026-11-17 — scripts/clipper_test.py --thinking-level). None =
  comportement serveur par défaut, inchangé pour tout appelant existant."""
  if raw is None:
    return None
  level = raw.strip().upper()
  if level not in _THINKING_LEVELS:
    raise HTTPException(status_code=400, detail=f"thinking_level doit être l'un de {sorted(_THINKING_LEVELS)}.")
  return level


class SourceCreateRequest(BaseModel):
  url: str
  start: Optional[float] = None  # secondes
  end: Optional[float] = None    # secondes
  audio_language: Optional[str] = None  # code piste (voir /probe), défaut = originale
  # false : Gemini seul, pas d'appel Whisper — recalage par silence plutôt
  # que par mot (brief point 7). Les sous-titres sur demande au rendu (phase
  # 4, transcription du segment rendu seulement) ne sont pas affectés.
  # Défaut piloté par CLIPPER_TRANSCRIBE_DEFAULT (pas encore passé à false).
  transcribe: bool = CLIPPER_TRANSCRIBE_DEFAULT
  thinking_level: Optional[str] = None  # LOW|MEDIUM|HIGH, défaut = GEMINI_THINKING_LEVEL serveur
  project_id: Optional[str] = None  # the project the analysis starts from (optional): it gets attached to it


class RetryRequest(BaseModel):
  steps: Optional[list[str]] = None  # sous-ensemble de clipper_store.ALL_STEPS, défaut = reprise au 1er pas incomplet
  force: bool = False                # requis pour relancer gemini/whisper si déjà en base (nouveau coût)
  thinking_level: Optional[str] = None  # LOW|MEDIUM|HIGH, défaut = GEMINI_THINKING_LEVEL serveur


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/probe")
async def probe_source(body: ProbeRequest, _user: dict = Depends(require_auth)):
  """Aperçu rapide (titre/durée/miniature/chaîne) avant de créer une source."""
  url = normalize_url(body.url)
  platform = detect_platform(url)

  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=platform in YTDLP_PROXY_PLATFORMS)
  except RuntimeError as e:
    _raise(ClipperError("SOURCE_UNSUPPORTED", f"Impossible de lire cette vidéo : {e}"))
    return  # pragma: no cover — _raise lève toujours

  if info["is_live"]:
    _raise(ClipperError("SOURCE_UNSUPPORTED", "Les lives en cours ne sont pas pris en charge."))

  return {
    "title":            info["title"],
    "duration":         info["duration"],
    "thumbnail":        info["thumbnail"],
    "platform":         platform,
    "channel_name":     info["channel_name"],
    "requires_range":   bool(info["duration"] and info["duration"] > CLIPPER_MAX_ANALYSIS_SECONDS),
    "audio_tracks":     info["audio_tracks"],
  }


@router.get("/credits")
async def get_credits(user: dict = Depends(require_auth)):
  """Crédits de l'utilisateur courant — jamais de tokens ni de coût ici, quel
  que soit le statut admin de l'appelant (route dédiée, pas un filtrage de
  champs sur l'endpoint admin — voir tableau de visibilité)."""
  credits = await clipper_store.db_get_quota_and_remaining(str(user["id"]))
  return {
    "quota":              credits["quota"],
    "bonus":               credits["bonus"],
    "remaining":           credits["remaining"],
    "analyses_this_period": credits["analyses_succeeded"],
    "clips_generated":     credits["clips_generated"],
    "minutes_analyzed":    credits["minutes_analyzed"],
    "period_start":        credits["period_start"].isoformat(),
    "period_end":          credits["period_end"].isoformat(),
  }


@router.post("/sources", status_code=201)
async def create_source(
  body: SourceCreateRequest,
  user: dict = Depends(require_auth),
):
  """Crée une source clipper et lance l'analyse en fond."""
  if "clipper" not in (user.get("features") or []):
    raise HTTPException(status_code=403, detail="Fonctionnalité clipper non activée pour ton compte.")

  thinking_level = _resolve_thinking_level(body.thinking_level)
  project = await launch_project(user, body.project_id)  # before any write (credit, row, task)

  user_id = str(user["id"])
  url = normalize_url(body.url)
  platform = detect_platform(url)

  active = await clipper_store.db_get_active_source_for_user(user_id)
  if active:
    raise HTTPException(
      status_code=409,
      detail={
        "message": "Une analyse est déjà en cours, impossible d'en lancer une nouvelle.",
        "source_id": active["source_id"],
        "status": active["status"],
      },
    )

  # Brief phase B, tâche 3, 2026-11-18 : disjoncteur de facturation / plafond
  # budgétaire — AVANT toute écriture (crédit, enqueue), pour une tâche
  # créée qui ne coûterait jamais rien dans ces deux cas. Les analyses déjà
  # lancées ne sont jamais concernées, seul le LANCEMENT d'une nouvelle l'est.
  try:
    await budget.assert_launch_allowed()
  except ClipperError as e:
    _raise(e)
    return  # pragma: no cover

  credits = await clipper_store.db_get_quota_and_remaining(user_id)
  if credits["remaining"] <= 0:
    _raise(ClipperError("QUOTA_EXCEEDED", "Plus de crédits d'analyse IA disponibles pour ce compte (quota + bonus épuisés)."))

  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=platform in YTDLP_PROXY_PLATFORMS)
  except RuntimeError as e:
    _raise(ClipperError("SOURCE_UNSUPPORTED", f"Impossible de lire cette vidéo : {e}"))
    return  # pragma: no cover

  if info["is_live"]:
    _raise(ClipperError("SOURCE_UNSUPPORTED", "Les lives en cours ne sont pas pris en charge."))

  try:
    start_s, end_s = resolve_analysis_range(info["duration"], body.start, body.end)
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  except ClipperError as e:
    _raise(e)
    return  # pragma: no cover

  audio_language_used, audio_language_fallback = resolve_audio_language(
    body.audio_language, info["audio_tracks"],
  )

  await clipper_store.db_record_launch(user_id)

  source = await clipper_store.create_source(
    user_id=user_id, url=url, source_webpage_url=info["webpage_url"], platform=platform,
    title=info["title"], duration_seconds=info["duration"], thumbnail_url=info["thumbnail"],
    channel_id=info["channel_id"], channel_name=info["channel_name"],
    requested_start_seconds=start_s, requested_end_seconds=end_s,
    transcribe=body.transcribe, project_id=str(project["id"]) if project else None,
  )
  if project:
    await projects.attach_analysis(project, {**source, "id": source["source_id"], "channel_name": info["channel_name"], "thumbnail_url": info["thumbnail"]}, start_s, end_s)
  await clipper_store.update_source(
    source["source_id"],
    audio_language_requested=body.audio_language,
    audio_language_used=audio_language_used,
    audio_language_fallback=audio_language_fallback,
  )

  # Ordonnancement via la file (brief phase A) — run_analysis n'est plus
  # jamais appelée directement par l'API, qui ne fait qu'enqueuer : c'est le
  # worker (service séparé) qui l'exécutera.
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
  source = clipper_store.get_source(source_id) or await clipper_store.db_get_source(source_id)
  if not source:
    raise HTTPException(status_code=404, detail="Source introuvable.")
  if str(source["user_id"]) != str(user["id"]) and not user["is_admin"]:
    raise HTTPException(status_code=403, detail="Accès refusé.")

  source = await _with_fresh_files(source)
  await retention.touch_source(source_id)  # lecteur / éditeur : garde le proxy et l'audio 48 h de plus
  moments, rejected_moments = [], []
  if source["status"] == clipper_store.ANALYZED:
    moments = await clipper_store.db_get_moments(source_id)
    rejected_moments = await clipper_store.db_get_rejected_moments(source_id)

  step_history = await clipper_store.db_get_step_history(source_id) if user["is_admin"] else None
  task_status = await task_queue.get_latest_task_for_entity("clipper_source", source_id) if user["is_admin"] else None
  gemini_runs = await clipper_store.db_get_gemini_runs(source_id) if user["is_admin"] else None
  return await _source_view(
    source, moments, is_admin=user["is_admin"], rejected_moments=rejected_moments, step_history=step_history,
    task_status=task_status, gemini_runs=gemini_runs, signer=await media_tokens.signer_for(user),
  )


@router.get("/history")
async def get_history(
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  user_id: Optional[str] = Query(None, description="Admin uniquement : historique d'un autre compte"),
  user: dict = Depends(require_auth),
):
  """Historique paginé — les fichiers purgés ne font jamais disparaître une
  analyse de cette liste, seules les données (jamais purgées) sont lues ici."""
  if user_id and not user["is_admin"]:
    raise HTTPException(status_code=403, detail="Accès refusé.")
  target_user_id = user_id if (user_id and user["is_admin"]) else str(user["id"])

  rows = await clipper_store.db_list_history(target_user_id, limit, offset)
  total = await clipper_store.db_count_history(target_user_id)
  signer = await media_tokens.signer_for(user)
  return {
    "total": total,
    "items": [_history_list_item_view(r, is_admin=user["is_admin"], signer=signer) for r in rows],
    "media_expires_at": signer.expires_at,
  }


@router.get("/history/{source_id}")
async def get_history_detail(source_id: str, user: dict = Depends(require_auth)):
  """Détail complet d'une analyse passée — contenus, transcription par
  extrait, lien horodaté vers la source. Jamais de tokens/coût/reason pour
  un non-admin (même filtrage que GET /clipper/sources/{id}).

  404 (pas 403) sur un mauvais propriétaire : on ne révèle pas qu'une source
  d'un autre compte existe."""
  source = clipper_store.get_source(source_id) or await clipper_store.db_get_source(source_id)
  if not source or (str(source["user_id"]) != str(user["id"]) and not user["is_admin"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")

  source = await _with_fresh_files(source)
  await retention.touch_source(source_id)
  moments = await clipper_store.db_get_moments(source_id)
  rejected_moments = await clipper_store.db_get_rejected_moments(source_id)
  step_history = await clipper_store.db_get_step_history(source_id) if user["is_admin"] else None
  task_status = await task_queue.get_latest_task_for_entity("clipper_source", source_id) if user["is_admin"] else None
  gemini_runs = await clipper_store.db_get_gemini_runs(source_id) if user["is_admin"] else None
  return await _history_detail_view(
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
    raise HTTPException(status_code=404, detail="Contenu introuvable.")
  await authorize_file_request(token, credentials, conn, media_tokens.KIND_MOMENT_THUMBNAIL, moment_id, moment["user_id"])

  path = moment.get("thumbnail_path")
  # Les miniatures survivent à l'expiration des vidéos (quelques Ko, non
  # recréables sans retélécharger) : seul un fichier absent est un 404.
  if not path or not paths.is_under_storage(path) or not os.path.isfile(path):
    raise HTTPException(status_code=404, detail="Miniature indisponible (non générée).")
  return FileResponse(path, media_type="image/jpeg")


@router.post("/moments/{moment_id}/transcribe", status_code=202)
async def transcribe_moment(moment_id: str, user: dict = Depends(require_auth)):
  """Lance la transcription Whisper (langue d'origine) de CET extrait seul (brief phase C,
  tâche 5, 2026-11-18) — pour les sous-titres, indépendamment de la
  transcription pleine vidéo faite pendant l'analyse. Toujours via la file
  (brief phase A) : jamais exécutée directement ici."""
  moment = await clipper_store.db_get_moment_with_owner(moment_id)
  if not moment or (str(moment["user_id"]) != str(user["id"]) and not user["is_admin"]):
    raise HTTPException(status_code=404, detail="Contenu introuvable.")
  task_id = await task_queue.enqueue_task(
    task_type=CLIPPER_EXTRACT_TRANSCRIBE_TASK_TYPE, queue_name=CLIPPER_QUEUE_NAME, user_id=str(user["id"]),
    payload={"moment_id": moment_id},
    related_entity_type="clipper_moment", related_entity_id=moment_id,
  )
  return {"task_id": task_id, "moment_id": moment_id, "status": "queued"}


async def _owned_source(source_id: str, user: dict) -> dict:
  source = await clipper_store.db_get_source(source_id)
  if not source or (str(source["user_id"]) != str(user["id"]) and not user["is_admin"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")
  return source


@router.post("/sources/{source_id}/proxy-url")
async def get_source_proxy_url(source_id: str, user: dict = Depends(require_auth)):
  """URL signée du proxy 720p, utilisable directement dans `<video src>` (lecture
  progressive, seek) : jeton lié à CET utilisateur et à CETTE source, valable
  `storage_media_url_ttl_hours` (6 h par défaut). Seul endpoint qui demande le JWT."""
  await _owned_source(source_id, user)
  policy = await load_policy()
  token, expires_at = media_tokens.create_media_token(
    str(user["id"]), media_tokens.KIND_SOURCE_PROXY, source_id, policy.media_url_ttl_hours, user.get("token_version"))
  return media_tokens.media_url_response(f"/clipper/sources/{source_id}/proxy", token, expires_at)


@router.get("/sources/{source_id}/proxy")
async def get_source_proxy(source_id: str, request: Request, token: str = Query(..., min_length=1)):
  """Le proxy 720p de la source (lecteur des moments, cadrage, ajustement des
  bornes), via l'URL signée de POST /sources/{id}/proxy-url ; requêtes Range
  acceptées (206). Chaque lecture compte comme un accès : le fichier est gardé
  48 h de plus. Fichier expiré : 409 SOURCE_FILES_EXPIRED — le front appelle
  alors POST /clipper/sources/{id}/prepare."""
  source = await clipper_store.db_get_source(source_id)
  if not source:
    raise HTTPException(status_code=404, detail="Source introuvable.")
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
  """Prépare (retélécharge) la vidéo d'une source dont les fichiers ont
  expiré — via la file, SANS rappeler l'IA, sans aucun coût. Idempotent :
  fichiers présents -> `ready` ; déjà en préparation -> `preparing` ; sinon
  met la tâche en file. Suivi : GET /tracking/source_files/{id}[/stream]."""
  source = await _owned_source(source_id, user)
  if source["status"] in clipper_store.ACTIVE_STATUSES:
    raise HTTPException(status_code=409, detail="L'analyse de cette source est encore en cours.")
  await retention.touch_source(source_id)
  state = retention.source_files_state(source)
  if state == "ready":
    return {"source_id": source_id, "files_state": "ready", "files_message": None}
  if state == "preparing":
    task = await task_queue.get_latest_task_for_entity(RESTORE_ENTITY_TYPE, source_id)
    if task is not None and task["status"] in ("queued", "leased", "running"):
      return {"source_id": source_id, "files_state": "preparing", "files_message": FILES_PREPARING_MESSAGE, "task_id": str(task["id"])}
    await retention.clear_restore_request(source_id)  # demande restée sans tâche vivante : on la refait
  if not await retention.request_restore(source_id):
    return {"source_id": source_id, "files_state": "preparing", "files_message": FILES_PREPARING_MESSAGE}
  task_id = await task_queue.enqueue_task(
    task_type=RESTORE_TASK_TYPE, queue_name=CLIPPER_QUEUE_NAME, user_id=str(source["user_id"]),
    payload={"source_id": source_id}, related_entity_type=RESTORE_ENTITY_TYPE, related_entity_id=source_id,
  )
  return {"source_id": source_id, "files_state": "preparing", "files_message": FILES_PREPARING_MESSAGE, "task_id": task_id}


@router.post("/sources/{source_id}/retry")
async def retry_source(source_id: str, body: RetryRequest, user: dict = Depends(require_auth)):
  """Reprend une analyse FAILED (ou ANALYZED avec avertissements, pour
  refaire juste les miniatures/proxy) à partir du premier pas incomplet —
  ne rappelle jamais Gemini/Whisper si leur résultat est déjà en base, sauf
  force=true explicite sur ces étapes précises (brief point 4)."""
  thinking_level = _resolve_thinking_level(body.thinking_level)
  try:
    plan = await prepare_retry(source_id, str(user["id"]), body.steps, body.force, thinking_level)
  except ClipperError as e:
    _raise(e)
    return  # pragma: no cover

  # Le payload de la tâche ne retient JAMAIS `resume` (brief phase A,
  # points 2 et 8) : une reprise de cette même tâche (échec transitoire,
  # mort du worker) relit l'état courant en base, pas ce cliché figé ici.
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
  """Annule une analyse en cours (brief, suite tâche 6, 2026-11-18) —
  équivalent de DELETE /jobs/{id} pour le clipper, mais ne supprime JAMAIS
  la source ni ses données : seule l'analyse EN COURS s'arrête. Tout ce qui
  a déjà été produit (raw/lowres/audio, tranches Gemini déjà persistées)
  reste disponible pour un futur /retry. Aucun crédit consommé (jamais
  atteint : la source ne passe jamais par un succès)."""
  source = clipper_store.get_source(source_id) or await clipper_store.db_get_source(source_id)
  if not source or (str(source["user_id"]) != str(user["id"]) and not user["is_admin"]):
    raise HTTPException(status_code=404, detail="Source introuvable.")
  if source["status"] not in clipper_store.ACTIVE_STATUSES:
    raise HTTPException(status_code=409, detail=f"Cette analyse n'est pas en cours (statut : {source['status']}).")

  task = await task_queue.get_latest_task_for_entity("clipper_source", source_id)
  if task is None or task["status"] not in ("queued", "leased", "running"):
    raise HTTPException(status_code=409, detail="Aucune tâche en cours à annuler pour cette source.")

  await task_queue.cancel_task(str(task["id"]))
  return {"source_id": source_id, "detail": "Annulation demandée."}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _gemini_run_view(run: dict) -> dict:
  return {
    "chunk_index": run.get("chunk_index"), "attempt": run.get("attempt"), "status": run["status"],
    "gemini_model": run.get("gemini_model"), "prompt_version": run.get("prompt_version"),
    "thinking_level": run.get("thinking_level"),
    "input_tokens": run.get("input_tokens"), "output_tokens": run.get("output_tokens"),
    "thinking_tokens": run.get("thinking_tokens"),
    "created_at": run.get("created_at"), "finished_at": run.get("finished_at"),
    "error": run.get("error"),
    # 'started' sans jamais passer à 'done'/'failed' = un appel Gemini dont
    # on n'a jamais reçu la réponse (process tué en plein appel, brief phase
    # A, résistance, suite, 2026-11-18) — peut avoir été facturé côté Gemini
    # sans que ça apparaisse dans nos tokens/coûts enregistrés.
    "maybe_billed_no_response": run["status"] == "started",
  }


async def _source_view(
  source: dict, moments: list[dict], is_admin: bool = False, rejected_moments: list[dict] | None = None,
  step_history: list[dict] | None = None, task_status: dict | None = None, gemini_runs: list[dict] | None = None,
  signer: Optional[media_tokens.MediaSigner] = None,
) -> dict:
  start = source.get("requested_start_seconds")
  end = source.get("requested_end_seconds")
  rejected_moments = rejected_moments or []

  view = {
    "source_id":  str(source.get("source_id") or source.get("id")),
    "status":     source["status"],
    "title":      source.get("title"),
    "platform":   source.get("platform"),
    "message":    source.get("message"),
    "error":      source.get("error"),
    "error_code": source.get("error_code"),
    "created_at": source.get("created_at"),
    "updated_at": source.get("updated_at"),
    "audio_language_requested": source.get("audio_language_requested"),
    "audio_language_used":      source.get("audio_language_used"),
    "audio_language_fallback":  bool(source.get("audio_language_fallback")),
    # Juste un booléen, jamais le chemin — permet au front de proposer la
    # lecture/scrub dès que le proxy est prêt, sans attendre la fin complète
    # de l'analyse (le proxy tourne en tâche de fond, indépendant du reste).
    "proxy_ready": bool(source.get("proxy_path")) and source.get("purged_at") is None,
    # Suivi par étape + avertissements non bloquants (brief points 2-3) —
    # visibles utilisateur ET admin : ce ne sont pas des coûts/tokens, juste
    # un état d'avancement (le front en a besoin pour afficher un placeholder
    # miniature au lieu d'échouer, par exemple).
    "transcribe": bool(source.get("transcribe", True)),
    "steps":      source.get("steps") or {},
    "warnings":   source.get("warnings") or [],
    # Les données (source, contenus) ne sont jamais purgées — seuls les
    # fichiers vidéo (proxy 720p, audio) expirent, 48 h après le dernier
    # accès, et reviennent tout seuls via POST /clipper/sources/{id}/prepare.
    # `files_state` : ready | expired | preparing (« préparation de la
    # vidéo »). Les miniatures, elles, restent servies.
    **_files_view(source),
    # Durée de vidéo analysée : visible utilisateur ET admin (voir tableau de
    # visibilité) — distinct des tokens/coûts, réservés à l'admin ci-dessous.
    "analyzed_start_seconds": float(start) if start is not None else None,
    "analyzed_end_seconds":   float(end) if end is not None else None,
    "analyzed_minutes":       round((float(end) - float(start)) / 60, 2) if start is not None and end is not None else None,
    "project_id": str(source["project_id"]) if source.get("project_id") else None,
    "moments": [_moment_view(m, is_admin, signer) for m in moments],
    # Écartés par verify (verify_status = verify_rejected) — jamais cachés,
    # juste séparés : le front les affiche dans une section repliée, et
    # l'utilisateur peut en sélectionner un comme un contenu normal (brief
    # qualité, suite, 2026-11-17).
    "rejected_moments": [_moment_view(m, is_admin, signer) for m in rejected_moments],
  }

  if is_admin:
    all_moments = moments + rejected_moments
    # Tokens, coûts, modèles, version de prompt : jamais exposés à un compte
    # non-admin, quel que soit le front qui consomme cette réponse.
    view.update({
      "prompt_version":       source.get("prompt_version"),
      "gemini_model":         source.get("gemini_model"),
      "gemini_tokens":        source.get("gemini_tokens"),
      "gemini_input_tokens":  source.get("gemini_input_tokens"),
      "gemini_output_tokens": source.get("gemini_output_tokens"),
      "gemini_thinking_tokens": source.get("gemini_thinking_tokens"),
      "transcribe_model":     source.get("transcribe_model"),
      "transcribe_minutes":   float(source["transcribe_minutes"]) if source.get("transcribe_minutes") is not None else None,
      "cost_estimate":        float(source["cost_estimate"]) if source.get("cost_estimate") is not None else None,
      # Coût/tokens de verify TOUJOURS à part de cost_estimate ci-dessus
      # (brief qualité point 2) — sommés sur TOUS les moments (actifs ET
      # écartés : un contenu rejeté a quand même coûté un appel verify),
      # depuis les moments plutôt que dénormalisés sur la source,
      # verify_model pouvant différer d'un moment à l'autre si
      # GEMINI_VERIFY_MODEL a changé entre deux /retry.
      "verify_input_tokens":    sum(m.get("verify_input_tokens") or 0 for m in all_moments),
      "verify_output_tokens":   sum(m.get("verify_output_tokens") or 0 for m in all_moments),
      "verify_thinking_tokens": sum(m.get("verify_thinking_tokens") or 0 for m in all_moments),
      "verify_cost_estimate":   await estimate_verify_cost(
        sum(m.get("verify_input_tokens") or 0 for m in all_moments),
        sum(m.get("verify_output_tokens") or 0 for m in all_moments),
        sum(m.get("verify_thinking_tokens") or 0 for m in all_moments),
      ),
      # Historique par tentative (brief phase A, résistance, suite,
      # 2026-11-18, point 2) — durées/horodatages/erreur de CHAQUE
      # tentative de chaque étape, jamais écrasé contrairement à `steps`
      # ci-dessus (qui ne garde que le dernier état). Admin seulement.
      #
      # clipper_store._json_safe_row réappliqué ici en défense en profondeur
      # (bug réel corrigé, 2026-11-19 : "Object of type UUID is not JSON
      # serializable" coupait net le flux SSE admin dès que step_history/
      # gemini_runs avait au moins une ligne — _sse_event sérialise avec un
      # json.dumps NU, pas l'encodeur de FastAPI). Les deux appelants réels
      # (db_get_step_history/db_get_gemini_runs) sont déjà corrigés à la
      # source ; réappliqué ici aussi pour ne jamais redépendre
      # silencieusement de ça pour un futur appelant qui l'oublierait.
      "step_history": [clipper_store._json_safe_row(h) for h in (step_history or [])],
      # État RÉEL de l'ordonnancement (brief tâche 1, 2026-11-18) : `steps`
      # ci-dessus ne dit rien de "en file, pas encore pris par un worker" ni
      # "tentative 2/3 en cours" avant que l'étape en échec n'ait eu la
      # chance de reposer son propre message — ce bloc le rend explicite,
      # peu importe où en est le pipeline lui-même. Admin seulement (détail
      # d'infrastructure, pas une donnée utilisateur).
      "task_status": (
        {
          "status": task_status["status"], "attempt": task_status["attempt"],
          "max_attempts": task_status["max_attempts"], "locked_by": task_status.get("locked_by"),
          "error_kind": task_status.get("error_kind"),
        } if task_status else None
      ),
      # Historique des appels Gemini PAR TRANCHE, y compris 'started' jamais
      # résolus (brief phase A, résistance, suite, 2026-11-18, tâche 1) —
      # jamais exposé avant cette tâche. Admin seulement.
      "gemini_runs": [_gemini_run_view(clipper_store._json_safe_row(r)) for r in (gemini_runs or [])],
    })

  return view


def _moment_view(m: dict, is_admin: bool, signer: Optional[media_tokens.MediaSigner] = None) -> dict:
  # verify (brief qualité, suite) : si le run a corrigé le texte
  # (verify_status == verified_corrected), ce sont CES textes qui sont
  # montrés — TOUS à la fois (display_* ET publish_*, bug réel corrigé :
  # seul publish_title était remplacé auparavant, display_title gardait le
  # texte erroné). Les textes bruts de Gemini restent en base pour le
  # debug/admin (jamais écrasés).
  texts = effective_texts(m)
  display_title       = texts["display_title"]
  display_description = texts["display_description"]
  publish_title        = texts["publish_title"]
  publish_hook         = texts["publish_hook"]
  publish_description  = texts["publish_description"]
  publish_hashtags     = texts["publish_hashtags"]

  def _segment_view(s: dict) -> dict:
    seg = {"start": float(s["start"]), "end": float(s["end"])}
    if is_admin:
      # start_visual/end_visual : jamais montrés à l'utilisateur (usage
      # interne, debug de l'étape verify) — mêmes conditions que `reason`.
      seg["start_visual"] = s.get("start_visual")
      seg["end_visual"] = s.get("end_visual")
    return seg

  view = {
    "id":                   str(m["id"]),
    "format":               m["format"],
    "theme":                m.get("theme"),
    "segments":             [_segment_view(s) for s in (m.get("segments") or [])],
    "category":             m["category"],
    "display_title":        display_title,
    "display_description":  display_description,
    "publish_title":        publish_title,
    "publish_hook":         publish_hook,
    "publish_description":  publish_description,
    "publish_hashtags":     publish_hashtags or [],
    "score":                int(m["score"]) if m.get("score") is not None else None,
    "monetizable":          bool(m.get("monetizable")),
    "verify_status":        m.get("verify_status"),
    # Peut 404 si les fichiers ont été purgés depuis — le front se base sur
    # `files_available` (côté source) pour savoir s'il doit même l'essayer.
    "thumbnail_url": _moment_thumbnail_url(str(m["id"]), signer) if m.get("thumbnail_path") else None,
  }
  if is_admin:
    # Texte libre généré par le modèle de verify (brief phase A, résistance,
    # suite, 2026-11-18, point 4) : repassé admin-only — l'utilisateur voit
    # `display_description`, jamais ce texte (qualité de génération non
    # garantie, occasionnellement abîmé par le modèle lui-même).
    view["verify_what_happens"] = m.get("verify_what_happens")
    view["reason"] = m.get("reason")
    # Textes bruts de Gemini, AVANT une éventuelle correction verify
    # (debug/admin uniquement, brief qualité point 2, étendu suite).
    view["gemini_display_title"] = m.get("display_title")
    view["gemini_display_description"] = m.get("display_description")
    view["gemini_publish_title"] = m["publish_title"]
    view["gemini_publish_hook"] = m.get("publish_hook")
    view["gemini_publish_description"] = m.get("publish_description")
    view["gemini_publish_hashtags"] = m.get("publish_hashtags") or []
    view["verify_input_tokens"] = m.get("verify_input_tokens")
    view["verify_output_tokens"] = m.get("verify_output_tokens")
    view["verify_thinking_tokens"] = m.get("verify_thinking_tokens")
  return view


def _moment_thumbnail_url(moment_id: str, signer: Optional[media_tokens.MediaSigner]) -> str:
  """A signed URL (usable in `<img>`, valid until `media_expires_at`); without a signer, the bare path (JWT required)."""
  return signer.moment_thumbnail(moment_id) if signer else f"/clipper/moments/{moment_id}/thumbnail"


def _history_list_item_view(row: dict, is_admin: bool, signer: Optional[media_tokens.MediaSigner] = None) -> dict:
  view = {
    "source_id":       str(row["id"]),
    "url":             row.get("url"),
    "title":           row.get("title"),
    "platform":        row.get("platform"),
    "status":          row.get("status"),
    "created_at":      row.get("created_at"),
    "transcribe":      bool(row.get("transcribe", True)),
    "warnings":        row.get("warnings") or [],
    "contents_count":  row.get("contents_count") or 0,
    **_files_view(row),
    "project_id": str(row["project_id"]) if row.get("project_id") else None,
    "thumbnail_url": (
      _moment_thumbnail_url(str(row["top_moment_id"]), signer)
      if row.get("top_moment_id") and row.get("top_thumbnail_path") else None
    ),
  }
  if is_admin:
    view.update({
      "prompt_version": row.get("prompt_version"),
      "gemini_model":   row.get("gemini_model"),
      "gemini_tokens": (
        (row.get("gemini_input_tokens") or 0) + (row.get("gemini_output_tokens") or 0) + (row.get("gemini_thinking_tokens") or 0)
      ),
      "cost_estimate": float(row["cost_estimate"]) if row.get("cost_estimate") is not None else None,
      "error_code":    row.get("error_code"),
    })
  return view


async def _history_detail_view(
  source: dict, moments: list[dict], is_admin: bool, rejected_moments: list[dict] | None = None,
  step_history: list[dict] | None = None, task_status: dict | None = None, gemini_runs: list[dict] | None = None,
  signer: Optional[media_tokens.MediaSigner] = None,
) -> dict:
  view = await _source_view(
    source, moments, is_admin, rejected_moments,
    step_history=step_history, task_status=task_status, gemini_runs=gemini_runs, signer=signer,
  )
  url = source.get("url")
  platform = source.get("platform")
  words = source.get("transcript_words") or []
  transcribe_enabled = bool(source.get("transcribe", True))

  for moment_view in view["moments"] + view["rejected_moments"]:
    segments = moment_view["segments"]
    first_start = segments[0]["start"] if segments else None
    moment_view["source_link"] = (
      timestamped_link(url, platform, first_start) if url and first_start is not None else None
    )
    moment_view["transcript"] = _slice_transcript(words, segments) if transcribe_enabled else None

  view["url"] = url
  return view


def _slice_transcript(words: list[dict], segments: list[dict]) -> list[dict]:
  """Transcription PAR EXTRAIT (historique, point 2) — pas une colonne à
  part, juste `transcript_words` (toute la plage analysée) filtré sur les
  bornes de ce contenu précis."""
  if not words or not segments:
    return []
  return [w for w in words if any(seg["start"] <= w["start"] < seg["end"] for seg in segments)]


async def current_source_view(source_id: str, is_admin: bool,
                              signer: Optional[media_tokens.MediaSigner] = None) -> Optional[tuple[dict, dict]]:
  """(source brute, vue filtrée selon is_admin) relues en base — l'analyse
  tourne dans un worker séparé, la mémoire de l'API n'est pas à jour.
  Utilisé par le suivi unifié (routers/tracking.py)."""
  source = await clipper_store.db_get_source_json_safe(source_id)
  if not source:
    return None
  moments, rejected_moments = [], []
  if source["status"] == clipper_store.ANALYZED:
    moments = await clipper_store.db_get_moments(source_id)
    rejected_moments = await clipper_store.db_get_rejected_moments(source_id)
  step_history = await clipper_store.db_get_step_history(source_id) if is_admin else None
  task_status = await task_queue.get_latest_task_for_entity("clipper_source", source_id) if is_admin else None
  gemini_runs = await clipper_store.db_get_gemini_runs(source_id) if is_admin else None
  view = await _source_view(
    source, moments, is_admin, rejected_moments,
    step_history=step_history, task_status=task_status, gemini_runs=gemini_runs, signer=signer,
  )
  return source, view
