"""Vues JSON du montage (rendus, vidéos, lots, scènes, presets).
Jamais de coût ni de token, quel que soit l'appelant ; l'admin voit en plus
le propriétaire et l'état technique de la tâche de file."""
from typing import Optional

from .. import montage_store

TERMINAL = montage_store.TERMINAL_STATUSES


def _error(render: dict) -> Optional[dict]:
  if not render.get("error"):
    return None
  error = {"code": render.get("error_code"), "message": render["error"]}
  if render.get("error_action"):
    error["action"] = render["error_action"]
  return error


def video_view(render: dict) -> dict:
  render_id = str(render["id"])
  return {
    "id": render_id,
    "file_url": f"/montage/videos/{render_id}/file",
    "thumbnail_url": f"/montage/videos/{render_id}/thumbnail" if render.get("thumbnail_path") else None,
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


def render_view(render: dict, is_admin: bool, task: Optional[dict] = None) -> dict:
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
    "video": video_view(render) if render["status"] == montage_store.DONE else None,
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


def batch_view(batch: dict, renders: list[dict], is_admin: bool) -> dict:
  return {
    "id": str(batch["id"]),
    "source_id": str(batch["source_id"]) if batch.get("source_id") else None,
    "title": batch.get("title"),
    "status": batch_status(renders),
    "counts": {status: sum(1 for r in renders if r["status"] == status)
               for status in (montage_store.QUEUED, montage_store.PREPARING, montage_store.RENDERING,
                              montage_store.DONE, montage_store.FAILED, montage_store.CANCELLED)},
    "email_sent": batch.get("email_sent_at") is not None,
    "created_at": batch.get("created_at"),
    "renders": [render_view(r, is_admin) for r in renders],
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
