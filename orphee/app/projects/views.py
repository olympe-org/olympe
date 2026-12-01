"""JSON views of projects.

They never carry AI costs or tokens, whoever the caller is (credits are user data)."""
from typing import Optional

from .. import deeplinks
from ..media_tokens import MediaSigner
from .constants import DEFAULT_TITLES, KIND_MOMENT


def _number(value) -> Optional[float]:
  return float(value) if value is not None else None


def _bounds(segments: list[dict]) -> list[dict]:
  """Only `{start, end}`, as floats: drops the AI's internal descriptions of each segment."""
  return [{"start": float(s["start"]), "end": float(s["end"])} for s in segments]


# ── Sources and selections ───────────────────────────────────────────────────

def source_view(row: dict) -> dict:
  start, end = _number(row.get("analysis_start_seconds")), _number(row.get("analysis_end_seconds"))
  has_analysis = bool(row.get("analysis_source_id"))
  return {
    "id": str(row["id"]),
    "position": row["position"],
    "url": row["url"],
    "platform": row["platform"],
    "title": row.get("title"),
    "channel_name": row.get("channel_name"),
    "duration_seconds": row.get("duration_seconds"),
    "thumbnail_url": row.get("thumbnail_url"),
    # The AI analysis range the user wants; null = the whole video.
    "analysis_range": {"start": start, "end": end} if start is not None else None,
    # The last analysis launched for this source; `stale` = the range changed since, so it must be redone.
    "analysis": {"source_id": str(row["analysis_source_id"]), "stale": bool(row["analysis_stale"])} if has_analysis else None,
    "created_at": row.get("created_at"),
    "updated_at": row.get("updated_at"),
  }


def original_segments(row: dict) -> Optional[list[dict]]:
  """The bounds the AI proposed for a selected moment, None for a manual range (no proposal)."""
  if row["kind"] != KIND_MOMENT or not row.get("moment_segments"):
    return None
  return _bounds(row["moment_segments"])


def selection_view(row: dict, signer: MediaSigner, include_scene: bool = True) -> dict:
  original = original_segments(row)
  view = {
    "id": str(row["id"]),
    "source_id": str(row["project_source_id"]),
    "kind": row["kind"],
    "moment_id": str(row["moment_id"]) if row.get("moment_id") else None,
    "position": row["position"],
    "label": row.get("label"),
    "segments": row["segments"],
    # The AI's bounds next to the adjusted ones: "AI proposal" goes back to `original_segments`.
    # null for a manual range. `modified`: the user adjusted the bounds.
    "original_segments": original,
    "modified": original is not None and _bounds(row["segments"]) != original,
    "has_scene": row.get("scene") is not None,
    "thumbnail_url": signer.moment_thumbnail(str(row["moment_id"])) if row.get("moment_has_thumbnail") else None,
    "created_at": row.get("created_at"),
    "updated_at": row.get("updated_at"),
  }
  if include_scene:
    view["scene"] = row.get("scene")
  return view


# ── Projects ─────────────────────────────────────────────────────────────────

def display_title(row: dict) -> str:
  """A project is never nameless: an old one without a title shows its type's default."""
  return row.get("title") or DEFAULT_TITLES[row["type"]]


def furthest_step(row: dict) -> str:
  """The most advanced step reached (the current one while nothing else is recorded)."""
  return row.get("furthest_step") or row["step"]


def _identity(row: dict) -> dict:
  return {
    "id": str(row["id"]),
    "type": row["type"],
    "step": row["step"],
    # Any step already reached can be gone back to without losing anything.
    "furthest_step": furthest_step(row),
    "status": row["status"],
    "title": display_title(row),
    "revision": row["revision"],
    "resume_url": deeplinks.studio_url(str(row["id"]), row["step"]),
    "created_at": row["created_at"],
    "updated_at": row["updated_at"],
    "archived_at": row.get("archived_at"),
  }


def project_summary(row: dict, signer: MediaSigner) -> dict:
  """A list row, without states or scenes.

  Thumbnail: the best analysed moment's (served by us, signed URL), else the source's own."""
  thumbnail = signer.moment_thumbnail(str(row["top_moment_id"])) if row.get("top_moment_id") else row.get("source_thumbnail_url")
  return {
    **_identity(row),
    "sources_count": row["sources_count"],
    "selections_count": row["selections_count"],
    # The moments of the sources' current analyses, and the finished renders launched from the project.
    "moments_count": row.get("moments_count"),
    "clips_count": row.get("clips_count"),
    "source_title": row.get("source_title"),
    "source_platform": row.get("source_platform"),
    "thumbnail_url": thumbnail,
  }


def project_ack(row: dict, changed: bool) -> dict:
  """The LIGHT answer to a save (PATCH): just enough to update the local revision."""
  return {
    "id": str(row["id"]),
    "type": row["type"],
    "step": row["step"],
    "furthest_step": furthest_step(row),
    "status": row["status"],
    "title": display_title(row),
    "revision": row["revision"],
    "updated_at": row["updated_at"],
    "changed": changed,
  }


# ── Attached tasks and full detail ───────────────────────────────────────────

def _task(kind: str, row: dict) -> dict:
  return {"kind": kind, "id": str(row["id"]), "status": row["status"], "title": row.get("title"),
          "created_at": row["created_at"], "updated_at": row.get("updated_at")}


def linked_view(linked: dict) -> dict:
  """The tasks (followed through `/tracking/{kind}/{id}`) and batches launched from the project."""
  return {
    "tasks": [
      *(_task("analysis", r) | {"url": r["url"]} for r in linked["analyses"]),
      *(_task("download", r) for r in linked["downloads"]),
      *(_task("render", r) | {"batch_id": str(r["batch_id"])} for r in linked["renders"]),
    ],
    "batches": [
      {"id": str(r["id"]), "title": r.get("title"), "source_id": str(r["source_id"]) if r.get("source_id") else None,
       "created_at": r["created_at"]}
      for r in linked["batches"]
    ],
  }


def project_detail(row: dict, sources: list[dict], selections: list[dict], linked: dict, videos: list[dict],
                   signer: MediaSigner, include_scenes: bool = True) -> dict:
  return {
    **_identity(row),
    "states": row.get("states") or {},
    "scene": row.get("scene") if include_scenes else None,
    "has_scene": row.get("scene") is not None,
    "sources": [source_view(s) for s in sources],
    "selections": [selection_view(s, signer, include_scenes) for s in selections],
    **linked_view(linked),
    "videos": videos,
    "media_expires_at": signer.expires_at,
  }
