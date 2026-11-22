"""Vues JSON du montage (rendus, vidéos, lots, scènes, presets).
Jamais de coût ni de token, quel que soit l'appelant ; l'admin voit en plus
le propriétaire et l'état technique de la tâche de file."""
from datetime import timedelta
from typing import Optional

from .. import montage_store
from ..media_tokens import MediaSigner
from ..videos.constants import FILE_STATE_TO_STATUS

TERMINAL = montage_store.TERMINAL_STATUSES


def _error(render: dict) -> Optional[dict]:
  if not render.get("error"):
    return None
  error = {"code": render.get("error_code"), "message": render["error"]}
  if render.get("error_action"):
    error["action"] = render["error_action"]
  return error


FILE_AVAILABLE = "available"
# Libellés affichés par le front (« expirée », « retirée du serveur »…).
FILE_STATE_LABELS = {
  "available": None,
  "expired": "expirée",
  "evicted": "retirée du serveur",
  "deleted": "supprimée",
}


def file_summary(render: dict, ttl_days: Optional[float] = None) -> dict:
  """État du fichier d'un rendu terminé (champs partagés par « Mes vidéos » et
  « Mon espace »). `ttl_days` : durée de rétention courante — la date
  d'expiration est finished_at + ttl, jamais stockée (l'admin peut la changer)."""
  file_state = render.get("file_state") or FILE_AVAILABLE
  available = file_state == FILE_AVAILABLE
  finished = render.get("finished_at")
  pinned = render.get("pinned_at") is not None
  return {
    "file_status": file_state,
    "file_status_label": FILE_STATE_LABELS.get(file_state),
    "file_available": available,
    "can_regenerate": not available,
    # A pinned video never expires.
    "expires_at": (finished + timedelta(days=ttl_days)) if (available and finished and ttl_days and not pinned) else None,
  }


def video_view(render: dict, ttl_days: Optional[float] = None, signer: Optional[MediaSigner] = None) -> dict:
  """The video of a finished render (the `video` block of a render).

  `signer` gives the thumbnail as a signed URL usable in `<img>` (else the bare path, JWT required).
  The full "My videos" list (`GET /videos`) has its own, unified view."""
  render_id = str(render["id"])
  summary = file_summary(render, ttl_days)
  thumbnail = signer.render_thumbnail(render_id) if signer else f"/montage/videos/{render_id}/thumbnail"
  return {
    "id": render_id,
    "kind": "render",
    "status": FILE_STATE_TO_STATUS.get(summary["file_status"], "ready"),
    "pinned": render.get("pinned_at") is not None,
    "project_id": str(render["project_id"]) if render.get("project_id") else None,
    "file_url": f"/montage/videos/{render_id}/file" if summary["file_available"] else None,
    **summary,
    "file_deleted_at": render.get("file_deleted_at"),
    "regenerated_render_id": str(render["regenerated_render_id"]) if render.get("regenerated_render_id") else None,
    # La miniature (≈ 100 Ko) survit à l'expiration du fichier vidéo : l'historique reste illustré.
    "thumbnail_url": thumbnail if render.get("thumbnail_path") else None,
    "duration_seconds": float(render["duration_seconds"]) if render.get("duration_seconds") is not None else None,
    "width": render.get("width"),
    "height": render.get("height"),
    "file_size_bytes": render.get("file_size_bytes"),
    "language": render.get("language"),
    "title": render.get("title"),
    "description": render.get("description"),
    "hashtags": render.get("hashtags") or [],
    "credits": render.get("credits") or [],
    "moment_id": str(render["moment_id"]) if render.get("moment_id") else None,
    "batch_id": str(render["batch_id"]),
    "created_at": render.get("created_at"),
    "finished_at": render.get("finished_at"),
  }


def render_view(render: dict, is_admin: bool, task: Optional[dict] = None, ttl_days: Optional[float] = None,
                signer: Optional[MediaSigner] = None) -> dict:
  view = {
    "id": str(render["id"]),
    "batch_id": str(render["batch_id"]),
    "scene_id": str(render["scene_id"]),
    "moment_id": str(render["moment_id"]) if render.get("moment_id") else None,
    "previous_render_id": str(render["previous_render_id"]) if render.get("previous_render_id") else None,
    "status": render["status"],
    "progress": float(render["progress"]) if render.get("progress") is not None else None,
    "message": render.get("message"),
    "error": _error(render),
    "warnings": render.get("warnings") or [],
    "created_at": render.get("created_at"),
    "updated_at": render.get("updated_at"),
    "project_id": str(render["project_id"]) if render.get("project_id") else None,
    "video": video_view(render, ttl_days, signer) if render["status"] == montage_store.DONE else None,
  }
  if is_admin:
    view["user_id"] = str(render["user_id"])
    view["task"] = (
      {"status": task["status"], "attempt": task["attempt"], "max_attempts": task["max_attempts"],
       "error_kind": task.get("error_kind"), "error": task.get("error")}
      if task else None
    )
  return view


def batch_status(renders: list[dict]) -> str:
  """`running` tant qu'un rendu n'est pas fini ; sinon `done` (tout réussi),
  `failed` (rien de réussi) ou `partial`."""
  if any(r["status"] not in TERMINAL for r in renders):
    return "running"
  done = sum(1 for r in renders if r["status"] == montage_store.DONE)
  if done == len(renders):
    return "done"
  return "failed" if done == 0 else "partial"


def batch_view(batch: dict, renders: list[dict], is_admin: bool, signer: Optional[MediaSigner] = None) -> dict:
  return {
    "id": str(batch["id"]),
    "project_id": str(batch["project_id"]) if batch.get("project_id") else None,
    "source_id": str(batch["source_id"]) if batch.get("source_id") else None,
    "title": batch.get("title"),
    "status": batch_status(renders),
    "counts": {status: sum(1 for r in renders if r["status"] == status)
               for status in (montage_store.QUEUED, montage_store.PREPARING, montage_store.RENDERING,
                              montage_store.DONE, montage_store.FAILED, montage_store.CANCELLED)},
    "email_sent": batch.get("email_sent_at") is not None,
    "created_at": batch.get("created_at"),
    "renders": [render_view(r, is_admin, signer=signer) for r in renders],
  }


def scene_view(scene_row: dict, versions: list[dict]) -> dict:
  return {
    "id": str(scene_row["id"]),
    "lineage_id": str(scene_row["lineage_id"]),
    "version": scene_row["version"],
    "scene": scene_row["scene"],
    "created_at": scene_row.get("created_at"),
    "versions": [{"id": str(v["id"]), "version": v["version"], "created_at": v.get("created_at")} for v in versions],
  }


def user_preset_view(row: dict) -> dict:
  return {
    "id": str(row["id"]), "name": row["name"], "description": row.get("description"),
    "category": "personal", "template": row["template"], "created_at": row.get("created_at"),
  }
