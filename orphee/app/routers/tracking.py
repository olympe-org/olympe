"""Suivi unifié — UN seul mécanisme pour le front, quel que soit le travail :
téléchargement simple (`download`), analyse clipper (`analysis`), rendu de
montage (`render`).

- GET /tracking/{kind}/{id}         : état courant (polling) ;
- GET /tracking/{kind}/{id}/stream  : SSE, un événement à chaque changement,
  fermé après l'état terminal.

Même enveloppe partout (voir orphee/docs/montage_scene_v1.md) :
{kind, id, status, phase, progress, message, error, updated_at, data}
- status : queued | running | done | failed | cancelled (commun) ;
- phase  : statut détaillé propre au type (ex. "downloading", "rendering") ;
- data   : vue complète propre au type (analyse : contenus détectés...).
Un id d'un autre compte renvoie 404 (on ne révèle pas son existence)."""
import json
from dataclasses import dataclass
from typing import AsyncGenerator, Awaitable, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from .. import clipper_store, montage_store, task_queue
from ..auth import require_auth
from ..montage.views import render_view
from ..montage_task_handler import RELATED_ENTITY_TYPE as RENDER_ENTITY
from ..task_events import bus as task_event_bus
from ..storage import retention
from .clipper import FILES_EXPIRED_MESSAGE, FILES_PREPARING_MESSAGE, current_source_view
from .video import current_job, job_view

router = APIRouter()

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
TERMINAL = {DONE, FAILED, CANCELLED}
DOWNLOAD_FAILED = "DOWNLOAD_FAILED"

_STATUS_MAP = {
  "download": {"pending": QUEUED, "downloading": RUNNING, "processing": RUNNING},
  "analysis": {"pending": QUEUED, "downloading": RUNNING, "analyzing": RUNNING, "analyzed": DONE, "expired": FAILED},
  "render": {"preparing": RUNNING, "rendering": RUNNING},
  # Fichiers d'une source (rétention) : `preparing` = « préparation de la
  # vidéo » ; `expired` = rien en cours, donc rien à attendre.
  "source_files": {"preparing": RUNNING, "ready": DONE, "expired": FAILED},
}


@dataclass(frozen=True)
class Snapshot:
  owner_id: str
  phase: str
  progress: Optional[float]
  message: Optional[str]
  error: Optional[dict]
  updated_at: object
  data: dict


def common_status(kind: str, phase: str) -> str:
  return _STATUS_MAP[kind].get(phase, phase)


def envelope(kind: str, item_id: str, snapshot: Snapshot) -> dict:
  return {
    "kind": kind, "id": item_id, "status": common_status(kind, snapshot.phase), "phase": snapshot.phase,
    "progress": snapshot.progress, "message": snapshot.message, "error": snapshot.error,
    "updated_at": snapshot.updated_at, "data": snapshot.data,
  }


def analysis_progress(steps: dict) -> Optional[float]:
  if not steps:
    return None
  finished = sum(1 for step in steps.values() if (step or {}).get("status") in ("done", "skipped"))
  return round(finished / len(clipper_store.ALL_STEPS), 3)


async def _download(item_id: str, is_admin: bool) -> Optional[Snapshot]:
  job = await current_job(item_id)
  if job is None:
    return None
  error = {"code": DOWNLOAD_FAILED, "message": job["error"]} if job.get("error") else None
  return Snapshot(str(job["user_id"]), job["status"], None, job.get("message"), error, job.get("updated_at"), job_view(job))


async def _analysis(item_id: str, is_admin: bool) -> Optional[Snapshot]:
  found = await current_source_view(item_id, is_admin)
  if found is None:
    return None
  source, view = found
  error = {"code": source.get("error_code"), "message": source["error"]} if source.get("error") else None
  return Snapshot(str(source["user_id"]), source["status"], analysis_progress(source.get("steps") or {}),
                  source.get("message"), error, source.get("updated_at"), view)


async def _render(item_id: str, is_admin: bool) -> Optional[Snapshot]:
  render = await montage_store.get_render(item_id)
  if render is None:
    return None
  task = await task_queue.get_latest_task_for_entity(RENDER_ENTITY, item_id) if is_admin else None
  view = render_view(render, is_admin, task)
  return Snapshot(str(render["user_id"]), render["status"], view["progress"], render.get("message"), view["error"],
                  render.get("updated_at"), view)


async def _source_files(item_id: str, is_admin: bool) -> Optional[Snapshot]:
  source = await clipper_store.db_get_source_json_safe(item_id)
  if source is None:
    return None
  state = retention.source_files_state(source)
  message = {"preparing": FILES_PREPARING_MESSAGE, "expired": FILES_EXPIRED_MESSAGE}.get(state)
  error = {"code": "SOURCE_FILES_EXPIRED", "message": FILES_EXPIRED_MESSAGE} if state == "expired" else None
  data = {"source_id": item_id, "files_state": state, "files_available": state == "ready",
          "proxy_ready": state == "ready" and bool(source.get("proxy_path"))}
  return Snapshot(str(source["user_id"]), state, None, message, error, source.get("updated_at"), data)


_LOADERS: dict[str, Callable[[str, bool], Awaitable[Optional[Snapshot]]]] = {
  "download": _download, "analysis": _analysis, "render": _render, "source_files": _source_files,
}


async def load(kind: str, item_id: str, user: dict) -> dict:
  loader = _LOADERS.get(kind)
  if loader is None:
    raise HTTPException(status_code=404, detail=f"Type de suivi inconnu : '{kind}' (download, analysis, render, source_files).")
  snapshot = await loader(item_id, user["is_admin"])
  if snapshot is None or (snapshot.owner_id != str(user["id"]) and not user["is_admin"]):
    raise HTTPException(status_code=404, detail="Élément introuvable.")
  return jsonable_encoder(envelope(kind, item_id, snapshot))


@router.get("/{kind}/{item_id}")
async def get_tracking(kind: str, item_id: str, user: dict = Depends(require_auth)):
  return await load(kind, item_id, user)


async def _events(kind: str, item_id: str, user: dict) -> AsyncGenerator[str, None]:
  last = None
  while True:
    try:
      event = await load(kind, item_id, user)
    except HTTPException as e:
      yield f"data: {json.dumps({'error': e.detail})}\n\n"
      return
    if event != last:
      yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
      last = event
    if event["status"] in TERMINAL:
      return
    await task_event_bus.wait_for_change()


@router.get("/{kind}/{item_id}/stream")
async def stream_tracking(kind: str, item_id: str, user: dict = Depends(require_auth)):
  await load(kind, item_id, user)  # 404 immédiat plutôt qu'un flux vide
  return StreamingResponse(
    _events(kind, item_id, user), media_type="text/event-stream",
    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
  )
