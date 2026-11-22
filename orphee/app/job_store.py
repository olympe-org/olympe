import asyncio
import contextvars
import json
import uuid
from datetime import datetime, timezone
from typing import Optional

import psycopg
from psycopg.rows import dict_row

from .config import DATABASE_URL
from .storage import fsops, paths, retention

# Brief, suite tâche 6, 2026-11-18 : reflète la progression d'un job
# exécuté par un WORKER vers orphee_tasks.progress (débit limité via
# task_queue.ProgressReporter), SANS changer la signature d'aucun appelant
# de update_job (yt_dlp.download, montage/renderer.py...) — posé une fois
# par le handler de tâche avant d'appeler le pipeline existant. Un
# ContextVar est correctement isolé PAR TÂCHE ASYNCIO (chaque
# asyncio.create_task en worker.py reçoit sa propre copie du contexte) :
# aucun risque de mélanger la progression de deux tâches concurrentes sur
# le même worker. None hors contexte de file (API elle-même pour le rendu,
# resté sur BackgroundTasks) -> comportement inchangé dans ce cas.
_current_progress_reporter: "contextvars.ContextVar" = contextvars.ContextVar(
  "_current_progress_reporter", default=None,
)

PENDING     = "pending"
DOWNLOADING = "downloading"
PROCESSING  = "processing"
DONE        = "done"
FAILED      = "failed"
CANCELLED   = "cancelled"

# Stockage en mémoire : job_id -> dict du job
_jobs: dict[str, dict] = {}

# Processus actifs : job_id -> [asyncio.subprocess.Process, ...]. Une liste
# et non un process unique : le clipper lance plusieurs téléchargements
# yt-dlp en parallèle sous le même job_id (variantes raw/360p/720p natives,
# brief point 2) et plusieurs ffmpeg concurrents (miniatures) — un simple
# dict écraserait les process précédents et les rendrait impossibles à tuer
# via cancel_job.
_processes: dict[str, list[asyncio.subprocess.Process]] = {}

# Jobs annulés volontairement (survit à purge_job, contrairement à _jobs) —
# permet à la pipeline de fond de distinguer une annulation d'un vrai échec
# quand le sous-processus tué remonte une erreur après coup.
_cancelled_ids: set[str] = set()


def final_path(user_id: str, job_id: str) -> str:
  return paths.job_final_path(user_id, job_id)


def cleanup_job_artifacts(user_id: str, job_id: str) -> None:
  """Supprime raw/, clips/ et overlays/ après un render réussi — garde final.mp4."""
  for sub in ("raw", "clips", "overlays"):
    fsops.delete_quietly(paths.job_subdir(user_id, job_id, sub), "job terminé : fichiers intermédiaires")


def purge_job(job_id: str) -> None:
  """Supprime le répertoire d'un job sur disque et le retire du store en mémoire."""
  job = _jobs.pop(job_id, None)
  if job:
    fsops.delete_quietly(paths.job_dir(job["user_id"], job_id), "job purgé de la mémoire")


def create_job(user_id: str, title: Optional[str]) -> dict:
  """Crée un nouveau job et initialise son répertoire sur disque."""
  job_id = str(uuid.uuid4())
  job = {
    "job_id":     job_id,
    "user_id":    user_id,
    "status":     PENDING,
    "title":      title,
    "created_at": datetime.now(timezone.utc).isoformat(),
    "updated_at": datetime.now(timezone.utc).isoformat(),
    "error":      None,
  }

  for sub in ("raw", "clips"):
    fsops.ensure_dir(paths.job_subdir(user_id, job_id, sub))

  _jobs[job_id] = job
  _persist(job)
  return job


def get_active_job_for_user(user_id: str) -> Optional[dict]:
  active = {PENDING, DOWNLOADING, PROCESSING}
  return next((j for j in _jobs.values() if j["user_id"] == user_id and j["status"] in active), None)

def get_active_jobs_for_user(user_id: str) -> list[dict]:
  active = {PENDING, DOWNLOADING, PROCESSING}
  return [j for j in _jobs.values() if j["user_id"] == user_id and j["status"] in active]


def get_job(job_id: str) -> Optional[dict]:
  return _jobs.get(job_id)


def set_progress_reporter(reporter) -> None:
  """À poser par le handler de tâche (brief, suite tâche 6, 2026-11-18)
  avant d'appeler le pipeline existant — `reporter` : un
  task_queue.ProgressReporter, ou None pour désactiver explicitement."""
  _current_progress_reporter.set(reporter)


def update_job(job_id: str, **kwargs) -> Optional[dict]:
  """Met à jour les champs d'un job et persiste sur disque.

  Reflète aussi vers orphee_tasks.progress si un ProgressReporter est posé
  (brief, suite tâche 6, 2026-11-18) — MÊME si ce job n'est pas dans la
  mémoire de CE process (`job is None`, cas d'un job exécuté par un worker
  séparé) : c'est justement le cas que ce reflet doit couvrir, donc on lit
  `status`/`message` depuis les kwargs reçus plutôt que depuis `job`."""
  job = _jobs.get(job_id)
  if job is not None:
    kwargs["updated_at"] = datetime.now(timezone.utc).isoformat()
    job.update(kwargs)
    _persist(job)

  reporter = _current_progress_reporter.get()
  if reporter is not None:
    reporter.report_soon({
      "status": kwargs.get("status", job.get("status") if job else None),
      "message": kwargs.get("message", job.get("message") if job else None),
    })

  return job


def register_process(job_id: str, process: asyncio.subprocess.Process) -> None:
  _processes.setdefault(job_id, []).append(process)

def unregister_process(job_id: str, process: Optional[asyncio.subprocess.Process] = None) -> None:
  """Désinscrit UN process précis (plusieurs peuvent tourner en parallèle
  sous le même job_id). Sans `process`, désinscrit tout (compat/nettoyage
  global) — à éviter si d'autres process du même job_id tournent encore."""
  if process is None:
    _processes.pop(job_id, None)
    return
  remaining = [p for p in _processes.get(job_id, []) if p is not process]
  if remaining:
    _processes[job_id] = remaining
  else:
    _processes.pop(job_id, None)

def get_processes(job_id: str) -> list[asyncio.subprocess.Process]:
  return list(_processes.get(job_id, []))


def cancel_job(job_id: str) -> bool:
  """Annule un job en cours : tue TOUS les process actifs (brief point 2 —
  plusieurs téléchargements/ffmpeg peuvent tourner en parallèle sous ce
  job_id) et met à jour le statut."""
  job = _jobs.get(job_id)
  if not job or job["status"] in (DONE, FAILED, CANCELLED):
    return False

  _cancelled_ids.add(job_id)

  for process in _processes.get(job_id, []):
    try:
      process.terminate()
    except ProcessLookupError:
      pass
  _processes.pop(job_id, None)

  update_job(job_id, status=CANCELLED)
  return True


def was_cancelled(job_id: str) -> bool:
  """Consomme le marqueur d'annulation — True une seule fois par job annulé."""
  if job_id in _cancelled_ids:
    _cancelled_ids.discard(job_id)
    return True
  return False


# ── Helpers DB appelés depuis les background tasks ────────────────────────────

async def db_insert_job(job_id: str, user_id: str, title: str, source_url: Optional[str] = None,
                        start_time: Optional[str] = None, duration: Optional[int] = None,
                        previous_job_id: Optional[str] = None, project_id: Optional[str] = None,
                        thumbnail_url: Optional[str] = None) -> None:
  """`source_url`/`start_time`/`duration` : ce qui a été demandé, gardé pour
  pouvoir régénérer le téléchargement quand son fichier a expiré.
  `project_id`: the project it starts from; `thumbnail_url`: the platform's thumbnail."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_jobs (id, user_id, title, status, source_url, dl_start_time, dl_duration, previous_job_id, "
      "project_id, thumbnail_url) VALUES (%s, %s, %s, 'pending', %s, %s, %s, %s, %s, %s)",
      (job_id, user_id, title, source_url, start_time, duration, previous_job_id, project_id, thumbnail_url),
    )

async def db_update_job_status(job_id: str, status: str, error: Optional[str] = None, file_size_bytes: Optional[int] = None, duration_seconds: Optional[int] = None) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_jobs SET status = %s, error = %s, file_size_bytes = %s, duration_seconds = %s, "
      "finished_at = CASE WHEN %s = 'done' THEN now() ELSE finished_at END WHERE id = %s",
      (status, error, file_size_bytes, duration_seconds, status, job_id),
    )

async def db_get_active_job_for_user(user_id: str) -> Optional[dict]:
  """Source de vérité DB pour "un job actif existe déjà" (brief, tâche 6,
  2026-11-18) — contrairement à get_active_job_for_user (en mémoire,
  PAR PROCESS), fonctionne quel que soit le process qui exécute réellement
  le job (l'API pour un rendu, un worker séparé pour un téléchargement sur
  la file) : sans ça, un job dont la progression est tenue par un AUTRE
  process resterait vu comme "pending" indéfiniment par cette API, bloquant
  tout nouveau job pour cet utilisateur pour toujours."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT id, status FROM orphee_jobs WHERE user_id = %s AND status IN ('pending', 'downloading', 'processing') "
        "ORDER BY created_at DESC LIMIT 1",
        (user_id,),
      )
      row = await cur.fetchone()
  return {"job_id": str(row["id"]), "status": row["status"]} if row else None


async def db_get_job(job_id: str) -> Optional[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_jobs WHERE id = %s", (job_id,))
      row = await cur.fetchone()
  return dict(row) if row else None

async def db_delete_job(job_id: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_jobs WHERE id = %s", (job_id,))


async def db_recover_interrupted_jobs() -> int:
  """Repasse en FAILED les jobs restés 'pending'/'downloading'/'processing' —
  job_store étant en mémoire, un redémarrage tue leur tâche de fond sans que
  la DB le sache. Appelé une fois au démarrage. Retourne le nombre de jobs concernés."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_jobs SET status = 'failed',
          error = 'Le traitement a été interrompu, relance-le.'
        WHERE status IN ('pending', 'downloading', 'processing')
        RETURNING id
        """,
      )
      rows = await cur.fetchall()
    await conn.commit()
  return len(rows)

async def db_cleanup_max_jobs(user_id: str, max_jobs: int) -> None:
  """Au-delà de `max_jobs` téléchargements conservés, le FICHIER des plus
  anciens est retiré du serveur (statut « retirée du serveur », régénérable) ;
  la ligne n'est jamais supprimée : les données sont éternelles."""
  rows = await retention.list_available_jobs(user_id)            # les plus anciens d'abord
  excess = len(rows) - max_jobs
  if excess > 0:
    # A pinned video counts toward the total but is never removed.
    removable = [row for row in rows if row["pinned_at"] is None]
    await retention.purge_job_files(removable[:excess], "max_jobs", "evicted")


async def db_increment_user_metrics(user_id: str, duration_seconds: int, clips_used: int) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_users SET
        total_videos_created   = total_videos_created   + 1,
        total_duration_seconds = total_duration_seconds + %s,
        total_clips_used       = total_clips_used       + %s
      WHERE id = %s
      """,
      (duration_seconds, clips_used, user_id),
    )


async def db_increment_metrics(duration_seconds: int, clips_used: int) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_metrics SET
        total_videos_created   = total_videos_created   + 1,
        total_duration_seconds = total_duration_seconds + %s,
        total_clips_used       = total_clips_used       + %s
      """,
      (duration_seconds, clips_used),
    )


def _persist(job: dict) -> None:
  """Écrit l'état du job dans job.json pour inspection manuelle."""
  try:
    with open(paths.job_metadata_path(job["user_id"], job["job_id"]), "w") as f:
      json.dump(job, f, indent=2)
  except OSError:
    pass
