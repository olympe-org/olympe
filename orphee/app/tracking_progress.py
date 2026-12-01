"""What the front shows on top of a task's state: a readable step label, the queue position and an
estimate of the time left.

Added to the tracking envelope (`GET /tracking/...`):
  step         short French label, ready to display (always present);
  queue        {position, label} while the task waits, else null;
  eta_seconds  estimated seconds left (rounded to 5, then 10, then 30 s), or null.

The estimate uses the median duration of recent successful tasks of the same type; a fixed value
only for the very first run. Labels and computations are pure functions."""
import logging
import math
import time
from datetime import datetime, timezone
from typing import Optional

from . import config, job_store, pg, task_queue, tracking_history

# Tracking kind -> (entity type linked to its queue task, queue task type).
_TASKS = {
  "download": ("video_job", "video_download"),
  "analysis": ("clipper_source", "clipper_analysis"),
  "render": ("montage_render", "montage_render"),
  "source_files": ("clipper_source_restore", "clipper_source_restore"),
}

# Assumed duration (seconds) until a task of that kind has succeeded once.
DEFAULT_DURATION_SECONDS = {"download": 60.0, "analysis": 300.0, "render": 120.0, "source_files": 90.0}

# An analysis' current step -> label (same order as clipper_store.ALL_STEPS).
ANALYSIS_STEP_LABELS = {
  "download": "Téléchargement de la vidéo",
  "lowres_audio": "Préparation de l'audio",
  "gemini": "Repérage des meilleurs moments",
  "whisper": "Transcription de l'audio",
  "recalibrate": "Ajustement des passages",
  "thumbnails": "Création des miniatures",
  "proxy_720p": "Préparation de l'aperçu",
  "verify": "Vérification des moments",
}
_DOWNLOAD_LABELS = {"downloading": "Téléchargement de la vidéo", "processing": "Finalisation de la vidéo"}
_RENDER_LABELS = {"preparing": "Préparation des vidéos sources", "rendering": "Montage et classement"}
_SOURCE_FILES_LABEL = "Préparation de la vidéo"

_DONE_LABELS = {"download": "Vidéo prête", "analysis": "Analyse terminée", "render": "Vidéo prête", "source_files": "Vidéo prête"}
_FAILED_LABELS = {
  "download": "Le téléchargement a échoué", "analysis": "L'analyse a échoué", "render": "Le montage a échoué",
  "source_files": "La préparation a échoué",
}
_CANCELLED_LABELS = {
  "download": "Téléchargement annulé", "analysis": "Analyse annulée", "render": "Montage annulé", "source_files": "Préparation annulée",
}

_FINISHED = ("done", "failed", "cancelled")


# ── Labels (pure) ────────────────────────────────────────────────────────────

def ordinal_fr(position: int) -> str:
  return "1er" if position == 1 else f"{position}e"


def queue_label(position: Optional[int]) -> str:
  return f"En attente, {ordinal_fr(position)} dans la file" if position else "En attente"


def current_analysis_step(steps: dict) -> Optional[str]:
  """The current step: the one marked `running`, else the first one not finished yet."""
  order = list(ANALYSIS_STEP_LABELS)
  for name in order:
    if (steps.get(name) or {}).get("status") == "running":
      return name
  for name in order:
    if (steps.get(name) or {}).get("status", "pending") not in ("done", "skipped"):
      return name
  return None


def step_label(kind: str, status: str, phase: str, data: dict, position: Optional[int] = None) -> str:
  """A short French label for what the task is doing now."""
  if status == "done":
    return _DONE_LABELS.get(kind, "Terminé")
  if status == "failed":
    return _FAILED_LABELS.get(kind, "Échec")
  if status == "cancelled":
    return _CANCELLED_LABELS.get(kind, "Annulé")
  if status == "queued":
    return queue_label(position)

  if kind == "analysis":
    step = current_analysis_step((data or {}).get("steps") or {})
    return ANALYSIS_STEP_LABELS.get(step, "Analyse en cours")
  if kind == "download":
    return _DOWNLOAD_LABELS.get(phase, "Téléchargement en cours")
  if kind == "render":
    return _RENDER_LABELS.get(phase, "Montage en cours")
  return _SOURCE_FILES_LABEL


# ── Estimate (pure) ──────────────────────────────────────────────────────────

def round_eta(seconds: float) -> int:
  """Round UP to steps of 5 s (under a minute), 10 s (under 5 minutes), 30 s beyond.

  An estimate that moved every second would only retrigger the stream."""
  if seconds <= 0:
    return 0
  step = 5 if seconds < 60 else 10 if seconds < 300 else 30
  return math.ceil(seconds / step) * step


def estimate_remaining(status: str, progress: Optional[float], started_at: Optional[datetime], now: datetime,
                       typical: float, position: Optional[int], parallel: int) -> Optional[float]:
  """Seconds left.

  Queued: (tasks ahead + itself) x typical duration / tasks run in parallel.
  Running: what is left of the progress when it is known, else the typical duration minus the time already spent."""
  if status == "queued":
    return ((position or 1) * typical) / max(1, parallel)
  if status != "running":
    return None

  if progress is not None and 0.0 <= progress < 1.0:
    return typical * (1.0 - progress)
  elapsed = (now - started_at).total_seconds() if started_at else 0.0
  return max(typical * 0.1, typical - elapsed)


# ── Database ─────────────────────────────────────────────────────────────────

_typical_cache: dict[str, tuple[float, float]] = {}  # task type -> (when read, seconds)


async def typical_duration(kind: str) -> float:
  """The median duration (seconds) of the latest successful tasks of this kind, cached for
  TRACKING_ETA_CACHE_SECONDS; the kind's default when there is no history."""
  task_type = _TASKS[kind][1]
  cached = _typical_cache.get(task_type)
  if cached and time.monotonic() - cached[0] < config.TRACKING_ETA_CACHE_SECONDS:
    return cached[1]

  row = await pg.fetch_one(
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY secs) AS median FROM ("
    "  SELECT extract(epoch FROM finished_at - started_at) AS secs FROM orphee_tasks"
    "  WHERE task_type = %s AND status = 'done' AND started_at IS NOT NULL AND finished_at IS NOT NULL"
    "  ORDER BY finished_at DESC LIMIT %s) t",
    (task_type, config.TRACKING_ETA_SAMPLE))
  median = row["median"] if row else None
  value = float(median) if median is not None and median > 0 else DEFAULT_DURATION_SECONDS[kind]

  _typical_cache[task_type] = (time.monotonic(), value)
  return value


def _label_only(kind: str, status: str, phase: str, data: dict) -> dict:
  """The answer when there is no queue or estimate to give."""
  return {"step": step_label(kind, status, phase, data), "queue": None, "eta_seconds": None}


async def describe(kind: str, item_id: str, status: str, phase: str, progress: Optional[float], data: dict) -> dict:
  """`{step, queue, eta_seconds}` to add to the tracking envelope.

  A finished task has no queue or estimate. If the queue or the history cannot be read (an old row
  without a queue task, the database being down), tracking is still served: a label from the state,
  without position or estimate."""
  if status in _FINISHED:
    return _label_only(kind, status, phase, data)
  try:
    return await _describe_active(kind, item_id, status, phase, progress, data)
  except Exception as e:  # noqa: BLE001 - an estimate must never make tracking fail
    logging.getLogger(__name__).warning("Tracking %s %s: queue or estimate unreadable: %s", kind, item_id, e)
    return _label_only(kind, status, phase, data)


async def _describe_active(kind: str, item_id: str, status: str, phase: str, progress: Optional[float], data: dict) -> dict:
  task = await task_queue.get_latest_task_for_entity(_TASKS[kind][0], item_id)
  retry = job_store.retry_waiting(task) if kind == "download" else None
  if retry:     # between two attempts: said where the front shows a wait (step and queue label)
    message = job_store.retry_message(retry)
    return {"step": message, "queue": {"position": await task_queue.queue_position(str(task["id"])), "label": message},
            "eta_seconds": None}
  # Without a known queue task, trust the business task's own state.
  waiting = task["status"] == "queued" if task is not None else status == "queued"
  position = await task_queue.queue_position(str(task["id"])) if waiting and task is not None else None

  remaining = estimate_remaining(
    "queued" if waiting else "running", progress, task.get("started_at") if task else None,
    datetime.now(timezone.utc), await typical_duration(kind), position, config.WORKER_CONCURRENCY)
  before = None
  if waiting and task is not None:
    try:
      before = await tracking_history.previous_title(str(task["id"]))
    except Exception as e:  # noqa: BLE001 - the position is still served
      logging.getLogger(__name__).warning("Tracking %s %s: previous task unreadable: %s", kind, item_id, e)
  return {
    "step": step_label(kind, "queued" if waiting else "running", phase, data, position),
    # `previous_title` is only there when a task of the SAME account goes before this one.
    "queue": {"position": position, "label": queue_label(position),
              **({"previous_title": before} if before else {})} if waiting else None,
    "eta_seconds": round_eta(remaining) if remaining is not None else None,
  }
