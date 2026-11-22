import asyncio
import os
import re
import shutil
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from .. import media_tokens, task_queue
from ..auth import require_auth
from ..file_serving import serve_video
from ..media_access import authorize_file_request
from ..projects.launch import launch_project
from ..storage import fsops, paths, quota, retention
from ..db import get_db
from ..job_store import (
  CANCELLED, DONE, FAILED,
  cancel_job, cleanup_job_artifacts, create_job, db_cleanup_max_jobs, db_delete_job,
  db_get_active_job_for_user, db_get_job, db_insert_job,
  db_increment_metrics, db_increment_user_metrics, db_update_job_status,
  final_path, get_job, purge_job, update_job, was_cancelled,
)
from ..services import yt_dlp
from ..services.email import send_video_cancelled, send_video_failed, send_video_ready

QUEUE_NAME = "video"
TASK_TYPE_DOWNLOAD = "video_download"

router = APIRouter()


# ── Schémas ──────────────────────────────────────────────────────────────────

class DownloadRequest(BaseModel):
  url: str
  start_time: Optional[str] = None
  duration: Optional[int] = None
  job_name: Optional[str] = None
  project_id: Optional[str] = None  # the project the download starts from (optional)


_MAX_FULL_DOWNLOAD_SECONDS = 3600


def _make_job_title(job_name: Optional[str], fallback: str) -> str:
  raw = (job_name or "").strip() or fallback
  # Retire les caractères qui casseraient un nom de fichier / header HTTP
  # (le titre finit dans le nom du fichier téléchargé et dans les emails).
  # S'applique aussi au fallback : pour /download, il peut venir du titre
  # de la vidéo source (contenu externe, donc pas de confiance a priori).
  return re.sub(r'[\r\n"/\\]', "", raw)[:100]


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/preview")
async def preview_download(
  url: str = Query(..., min_length=1),
):
  """Aperçu rapide (titre/durée/miniature) avant de lancer un vrai téléchargement.

  Public, sans JWT : la page d'aperçu est visible sans connexion, celle-ci
  n'est demandée qu'au moment de télécharger (POST /download).
  """
  try:
    return await yt_dlp.get_video_info(url)
  except RuntimeError as e:
    raise HTTPException(status_code=502, detail=str(e))


@router.post("/download", status_code=201)
async def create_download_job(body: DownloadRequest, user: dict = Depends(require_auth)):
  """Crée un job de téléchargement brut (pas de montage, juste la vidéo source)."""
  return await _create_download(body, user, None)


async def _create_download(body: DownloadRequest, user: dict, previous_job_id: Optional[str],
                           inherited_project_id: Optional[str] = None) -> dict:
  """Shared with POST /{id}/regenerate, which sets `previous_job_id` and `inherited_project_id`
  (a regeneration stays in the original project)."""
  project = await launch_project(user, body.project_id)
  project_id = str(project["id"]) if project else inherited_project_id
  has_start = bool(body.start_time and body.start_time.strip())
  if has_start != (body.duration is not None):
    raise HTTPException(
      status_code=400,
      detail="start_time et duration doivent être fournis ensemble, ou aucun des deux.",
    )

  user_id = str(user["id"])

  # L'appel réseau (quelques secondes) se fait AVANT le check de job actif,
  # pour garder la fenêtre entre check et create_job aussi courte que pour
  # /render — sinon un double-clic peut créer deux jobs actifs à la fois.
  try:
    info = await yt_dlp.get_video_info(body.url)
  except RuntimeError as e:
    raise HTTPException(status_code=502, detail=str(e))

  source_duration = info.get("duration")
  # On exige un timestamp dès qu'on ne peut pas prouver que la vidéo fait
  # moins d'1h (durée inconnue = live/extracteur sans durée => on bloque
  # plutôt que de risquer un téléchargement illimité).
  if not has_start and (not source_duration or source_duration > _MAX_FULL_DOWNLOAD_SECONDS):
    raise HTTPException(
      status_code=400,
      detail="Cette vidéo dépasse 1h (ou sa durée est inconnue) : un timestamp de début et une durée sont requis.",
    )

  active = await db_get_active_job_for_user(user_id)
  if active:
    raise HTTPException(
      status_code=409,
      detail={
        "message": "Un job est déjà en cours, impossible d'en lancer un nouveau.",
        "job_id": active["job_id"],
        "status": active["status"],
      },
    )

  now = datetime.now(ZoneInfo("Europe/Paris"))
  fallback_slug = info.get("title") or f"download-{user['username']}-{now.strftime('%Y-%m-%d-%Hh%M')}"
  slug = _make_job_title(body.job_name, fallback_slug)

  job = create_job(user_id=user_id, title=slug)
  await db_insert_job(job["job_id"], user_id, slug, body.url, body.start_time, body.duration, previous_job_id,
                      project_id, info.get("thumbnail"))

  # Brief, suite tâche 2 : sur la file (brief, tâche 6, 2026-11-18) — un
  # worker séparé l'exécute, avec son propre créneau de ressource et le
  # disjoncteur Pi déjà construit pour le clipper (même ressource physique).
  # Forme de la réponse HTTP inchangée (voir rapport autonome, "changements
  # d'API") : seule l'exécution change de process, pas ce qui est renvoyé ici.
  await task_queue.enqueue_task(
    task_type=TASK_TYPE_DOWNLOAD, queue_name=QUEUE_NAME, user_id=user_id,
    payload={
      "job_id": job["job_id"], "user_id": user_id, "max_jobs": user["max_jobs"],
      "url": body.url, "start_time": body.start_time, "duration": body.duration,
      "source_duration": source_duration,
    },
    related_entity_type="video_job", related_entity_id=job["job_id"],
  )

  return {
    "job_id":     job["job_id"],
    "status":     job["status"],
    "title":      job["title"],
    "created_at": job["created_at"],
    "error":      job["error"],
  }


@router.get("/last")
async def get_last_job(
  user: dict = Depends(require_auth),
  conn = Depends(get_db),
):
  """Retourne le dernier job de l'utilisateur connecté."""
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
  """Sert le final.mp4 d'un téléchargement terminé, requêtes Range acceptées.

  Deux accès : URL signée (`?token=`, obtenue par `POST /videos/{id}/play-url`) →
  lecture inline (`&download=1` : téléchargement forcé) ; JWT → téléchargement.
  """
  job = get_job(job_id) or await db_get_job(job_id)
  if not job:
    raise HTTPException(status_code=404, detail="Job introuvable.")
  by_token = await authorize_file_request(token, credentials, conn, media_tokens.KIND_JOB_FILE, job_id, job["user_id"])
  if job["status"] != DONE:
    raise HTTPException(status_code=409, detail=f"La vidéo n'est pas encore prête (statut : {job['status']}).")

  _assert_job_file_available(job)
  user_id = str(job["user_id"])
  path = final_path(user_id, job_id)
  if not os.path.exists(path):
    raise HTTPException(status_code=404, detail="Fichier final.mp4 introuvable sur le disque.")
  await retention.touch_job_download(job_id)  # protège ce fichier de l'expiration pendant la lecture

  return serve_video(request, path, f"{job['title']}_{job_id[:8]}.mp4", inline=by_token and not download, title=job["title"])


JOB_FILE_EXPIRED = "VIDEO_FILE_EXPIRED"


def _assert_job_file_available(job: dict) -> None:
  """410 (avec l'action « régénérer ») si le FICHIER a expiré / été retiré : la
  ligne (titre, URL, extrait) existe toujours — même contrat que les rendus."""
  state = job.get("file_state") or "available"
  if state != "available":
    raise HTTPException(status_code=410, detail={
      "code": JOB_FILE_EXPIRED, "file_status": state,
      "message": "Cette vidéo n'est plus sur le serveur (expirée ou retirée pour faire de la place).",
      "action": f"Régénère-la : POST /videos/{job['id']}/regenerate.",
    })


@router.post("/{job_id}/regenerate", status_code=201)
async def regenerate_job(job_id: str, user: dict = Depends(require_auth)):
  """Relance un téléchargement dont le fichier a expiré, avec la même URL et le
  même extrait. 409 si le fichier est toujours sur le serveur."""
  job = await db_get_job(job_id)
  if not job or str(job["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Job introuvable.")
  if job["status"] != DONE:
    raise HTTPException(status_code=409, detail="Seul un téléchargement terminé peut être régénéré.")
  if (job.get("file_state") or "available") == "available":
    raise HTTPException(status_code=409, detail="Cette vidéo est toujours sur le serveur : télécharge-la.")
  if not job.get("source_url"):
    raise HTTPException(status_code=409, detail="L'adresse d'origine de cette vidéo n'a pas été conservée : relance un téléchargement depuis son lien.")
  body = DownloadRequest(url=job["source_url"], start_time=job.get("dl_start_time"), duration=job.get("dl_duration"),
                         job_name=job.get("title"))
  return await _create_download(body, user, job_id, str(job["project_id"]) if job.get("project_id") else None)


@router.delete("/{job_id}/file")
async def delete_job_file(job_id: str, user: dict = Depends(require_auth)):
  """Supprime le FICHIER d'un de mes téléchargements (libère de l'espace) : la
  ligne reste dans « Mes vidéos » (`deleted`) et peut être régénérée."""
  job = await db_get_job(job_id)
  if not job or str(job["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Job introuvable.")
  if job["status"] != DONE:
    raise HTTPException(status_code=409, detail="Seul un téléchargement terminé a un fichier à supprimer.")
  if (job.get("file_state") or "available") != "available":
    raise HTTPException(status_code=409, detail="Le fichier de cette vidéo n'est déjà plus sur le serveur.")
  result = await retention.purge_job_files([job], "user_deleted", "deleted")
  if result.failures:
    raise HTTPException(status_code=500, detail="Le fichier n'a pas pu être supprimé, réessaie.")
  return {"id": job_id, "file_status": "deleted", "freed_bytes": result.freed_bytes,
          "detail": "Fichier supprimé ; la vidéo reste dans ton historique et peut être régénérée."}


@router.delete("/{job_id}")
async def delete_job(job_id: str, user: dict = Depends(require_auth)):
  """Supprime un job (actif ou terminé) — ou annule une tâche de la file
  encore active (brief, suite tâche 6, 2026-11-18). User = ses jobs
  uniquement, admin = tous les jobs."""
  mem_job = get_job(job_id)
  db_job  = mem_job or await db_get_job(job_id)
  if not db_job:
    raise HTTPException(status_code=404, detail="Job introuvable.")
  if str(db_job["user_id"]) != str(user["id"]) and not user["is_admin"]:
    raise HTTPException(status_code=403, detail="Accès refusé.")

  # Brief, suite tâche 6, 2026-11-18 : un téléchargement mis sur la file est
  # exécuté par un WORKER séparé — son sous-processus yt-dlp tourne dans CE
  # process-là, jamais dans celui de l'API (contrairement à mem_job, qui
  # EXISTE quand même puisque create_job() le pose ici à la création). Agir
  # directement ici (cancel_job/rmtree) serait une course avec le worker qui
  # écrit encore dans ces fichiers : on pose seulement cancel_requested et on
  # laisse le worker faire le travail réel (tuer yt-dlp, nettoyer, passer en
  # cancelled) via son heartbeat — jamais de suppression immédiate de la
  # ligne DB, pour que le SSE (repli DB) voie l'état CANCELLED proprement.
  active_task = await task_queue.get_latest_task_for_entity("video_job", job_id)
  if active_task is not None and active_task["status"] in ("queued", "leased", "running"):
    await task_queue.cancel_task(str(active_task["id"]))
    if user["is_admin"] and str(db_job["user_id"]) != str(user["id"]):
      await send_video_cancelled(str(db_job["user_id"]), job_id, db_job.get("title") or job_id)
    return {"detail": "Annulation demandée."}

  if mem_job:
    was_active = mem_job["status"] not in (DONE, FAILED, CANCELLED)
    is_admin_action = was_active and user["is_admin"] and str(db_job["user_id"]) != str(user["id"])
    cancel_job(job_id)
    if was_active:
      # Ne pas purger tout de suite : laisse le job en mémoire avec son statut
      # CANCELLED le temps qu'un flux SSE ouvert (l'utilisateur qui attend son
      # rendu) le voie passer par cet état terminal proprement, plutôt que de
      # tomber sur un job introuvable.
      fsops.delete_quietly(paths.job_dir(db_job["user_id"], job_id), "job annulé")
    else:
      purge_job(job_id)
    if is_admin_action:
      await send_video_cancelled(str(db_job["user_id"]), job_id, db_job.get("title") or job_id)
  else:
    fsops.delete_quietly(paths.job_dir(db_job["user_id"], job_id), "job supprimé par l'utilisateur")

  await db_delete_job(job_id)
  return {"detail": "Job supprimé."}


# ── Pipeline ──────────────────────────────────────────────────────────────────

async def _handle_pipeline_failure(job_id: str, user_id: str, e: Exception, clip_count: int, template: str) -> None:
  """Gère l'échec (ou l'annulation) d'un job en fond : statut, email, nettoyage disque.

  Commun à toutes les pipelines (render, download) pour éviter que chacune
  ré-implémente sa propre version de cette logique.
  """
  job_dir = paths.job_dir(user_id, job_id)

  if was_cancelled(job_id):
    # Le process a été tué volontairement (cancel_job) : ce n'est pas un vrai
    # échec, ne pas écraser le statut CANCELLED ni notifier d'erreur.
    fsops.delete_quietly(job_dir, "job annulé")
    return

  print(f"[pipeline] job={job_id} FAILED: {e}")
  update_job(job_id, status=FAILED, error=str(e), message=f"Erreur : {e}")
  await db_update_job_status(job_id, FAILED, error=str(e))
  job = get_job(job_id) or await db_get_job(job_id)
  await send_video_failed(
    user_id, job_id, job["title"] if job else job_id, str(e),
    clip_count=clip_count, template=template,
  )
  # Nettoie les fichiers disque mais garde le job en mémoire (status=FAILED)
  # pour que le générateur SSE puisse remonter l'erreur avant la fin de la connexion.
  fsops.delete_quietly(job_dir, "job échoué")


async def _run_download_pipeline(
  job_id: str,
  user_id: str,
  max_jobs: int,
  url: str,
  start_time: Optional[str],
  duration: Optional[int],
  source_duration: Optional[int],
) -> None:
  """Téléchargement brut, sans montage : juste la vidéo source (entière ou extrait)."""
  try:
    raw_dir = fsops.ensure_dir(paths.job_subdir(user_id, job_id, "raw"))

    source_file, _sections_used = await yt_dlp.download(
      job_id, url, raw_dir, start_time=start_time, duration=duration, faststart=True,
    )

    path = final_path(user_id, job_id)
    shutil.move(source_file, path)

    file_size = os.path.getsize(path) if os.path.exists(path) else None
    clip_duration = duration if duration is not None else source_duration

    update_job(job_id, status=DONE, message="Vidéo prête !")
    await db_update_job_status(job_id, DONE, file_size_bytes=file_size, duration_seconds=clip_duration)
    await db_increment_metrics(duration_seconds=clip_duration or 0, clips_used=1)
    await db_increment_user_metrics(user_id, duration_seconds=clip_duration or 0, clips_used=1)
    await db_cleanup_max_jobs(user_id, max_jobs)
    cleanup_job_artifacts(user_id, job_id)
    await quota.evict_after_batch(user_id, [job_id])   # quota dépassé : les plus anciennes vidéos (jamais celle-ci) perdent leur fichier
    job = get_job(job_id) or await db_get_job(job_id)
    await send_video_ready(
      user_id, job_id, job["title"] if job else job_id, clip_duration or 0,
      file_size=file_size, clip_count=1, template="download",
    )
  except asyncio.CancelledError:
    pass
  except Exception as e:
    await _handle_pipeline_failure(job_id, user_id, e, clip_count=1, template="download")


# ── État courant (suivi unifié, routers/tracking.py) ─────────────────────────

async def current_job(job_id: str) -> Optional[dict]:
  """État d'un job de téléchargement — toujours exécuté par un worker
  séparé : relu en base, avec statut/message en direct relus depuis
  orphee_tasks.progress (écrit à débit limité par le ProgressReporter du
  worker — orphee_jobs.status n'y passe jamais par 'downloading'). La copie
  en mémoire de CE process (posée par create_job) n'est jamais mise à jour
  par le worker : elle n'est pas consultée ici."""
  db_row = await db_get_job(job_id)
  if db_row is None:
    return None
  job = {**db_row, "job_id": str(db_row["id"]), "user_id": str(db_row["user_id"])}
  task_row = await task_queue.get_latest_task_for_entity("video_job", job_id)
  progress = (task_row or {}).get("progress") or {}
  if progress.get("status"):
    job["status"] = progress["status"]
  if progress.get("message"):
    job["message"] = progress["message"]
  return job


def job_view(job: dict) -> dict:
  view = {
    "job_id":     job["job_id"],
    "status":     job["status"],
    "title":      job["title"],
    "created_at": job["created_at"],
    "updated_at": job["updated_at"],
    "error":      job["error"],
    "project_id": str(job["project_id"]) if job.get("project_id") else None,
  }
  if job.get("message") is not None:
    view["message"] = job["message"]
  return view
