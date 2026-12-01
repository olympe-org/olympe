"""JSON view of a video in "My videos" (a render or a plain download).

It never carries AI costs or tokens; an admin also sees the owner."""
from datetime import datetime
from typing import Optional

from .. import deeplinks, publication
from ..downloads import media_type
from ..media_tokens import MediaSigner
from .constants import FILE_STATE_TO_STATUS, KIND_DOWNLOAD

# Labels shown for a file that is no longer there (same words as montage/views.FILE_STATE_LABELS, keyed by status).
STATUS_LABELS = {"ready": None, "expired": "expirée", "evicted": "retirée du serveur", "deleted": "supprimée"}


def publication_view(row: dict) -> Optional[dict]:
  """Copy-ready publication texts for a clip, in the publication language (the subtitles').

  `description_with_hashtags` is description, hashtags, then the source credits LAST, within 2,200
  characters (see publication.py). None for a render without any text, or for a download."""
  credits = [{"channel": c.get("channel"), "url": c.get("url")} for c in (row.get("credits") or [])]
  if row["kind"] == KIND_DOWNLOAD or not (row.get("title") or row.get("description") or credits):
    return None

  hashtags = publication.hashtag_list(row.get("hashtags") or [])
  composed = publication.compose(row.get("description") or "", hashtags, credits, row.get("language"))
  return {
    "language": row.get("language"),
    "title": row.get("title"),
    "description": (row.get("description") or "").strip(),
    "hashtags": hashtags,
    "description_with_hashtags": composed["text"],
    "credits": credits,
    "credits_text": composed["credits_text"],
    "length": composed["length"],
    "limits": publication.limits(),
  }


def announced_expiry(link_end: Optional[datetime], video: dict) -> Optional[datetime]:
  """The date to show for a share link: its own end (None for `until_file_expires`) or the end of
  the file, whichever comes first. None only when neither ends (a pinned video, no link duration).
  `video` is a row of videos/store."""
  available = (video.get("file_state") or "available") == "available"
  file_end = video.get("expires_at") if available else video.get("file_deleted_at")
  return min((d for d in (link_end, file_end) if d is not None), default=None)


def share_view(row: Optional[dict], video: dict) -> Optional[dict]:
  """The share link `row` of `video`. The stored duration is unchanged: only the announced date is
  capped, since pinning or an admin setting can move the file's."""
  if row is None:
    return None
  return {
    "url": deeplinks.share_url(row["token"]),
    "token": row["token"],
    "duration": row["duration"],
    "expires_at": announced_expiry(row.get("expires_at"), video),
    "created_at": row.get("created_at"),
  }


def _share_from_row(row: dict) -> Optional[dict]:
  """The share columns joined onto a video row, as a share view."""
  if not row.get("share_token"):
    return None
  return share_view({"token": row["share_token"], "duration": row["share_duration"],
                     "expires_at": row["share_expires_at"], "created_at": row["share_created_at"]}, row)


def file_url(kind: str, video_id: str) -> str:
  return f"/jobs/{video_id}/download" if kind == KIND_DOWNLOAD else f"/montage/videos/{video_id}/file"


def _thumbnail(row: dict, signer: MediaSigner) -> Optional[str]:
  """The picture on the server (signed URL) when there is one; else, for a download, the platform's."""
  if row["kind"] == KIND_DOWNLOAD:
    return signer.job_thumbnail(str(row["id"])) if row.get("has_thumbnail") else row.get("remote_thumbnail_url")
  return signer.render_thumbnail(str(row["id"])) if row.get("has_thumbnail") else None


def video_item(row: dict, signer: MediaSigner, viewer: dict) -> dict:
  video_id, kind = str(row["id"]), row["kind"]
  status = FILE_STATE_TO_STATUS.get(row["file_state"] or "available", "ready")
  ready = status == "ready"
  own = str(row["user_id"]) == str(viewer["id"])
  # Not while a regeneration is queued or running, nor once one replaced it (`regenerated_id`).
  regenerable = not ready and not row.get("regenerated_id")

  item = {
    "id": video_id,
    "kind": kind,
    "title": row.get("title"),
    "duration_seconds": row.get("duration_seconds"),
    # Downloads: the quality obtained ("1080p", "480p", "audio"; null when not recorded) and the
    # kind of file ("audio" = MP3, to play in <audio>).
    "quality": row.get("quality"),
    "requested_quality": row.get("requested_quality"),
    "media_type": media_type(row.get("quality") or row.get("requested_quality")),
    "origin": row.get("origin"),                      # clip | montage | download
    "montage_type": row.get("montage_type"),          # compilation | ranking, montages only
    "source": {"title": row.get("source_title"), "channel": row.get("source_channel"), "url": row.get("source_url")},
    "width": row.get("width"),
    "height": row.get("height"),
    "thumbnail_url": _thumbnail(row, signer),
    "status": status,
    "status_label": STATUS_LABELS[status],
    "can_regenerate": regenerable,
    "file_size_bytes": row.get("file_size_bytes"),
    "expires_at": row.get("expires_at"),
    "pinned": row.get("pinned_at") is not None,
    "project_id": str(row["project_id"]) if row.get("project_id") else None,
    "file_url": file_url(kind, video_id) if ready else None,
    "regenerate_url": f"/videos/{video_id}/regenerate" if regenerable else None,
    "regenerated_id": str(row["regenerated_id"]) if row.get("regenerated_id") else None,
    "link": deeplinks.video_url(video_id),
    "share": _share_from_row(row) if own else None,
    "publication": publication_view(row),
    "moment_id": str(row["moment_id"]) if row.get("moment_id") else None,
    "batch_id": str(row["batch_id"]) if row.get("batch_id") else None,
    "language": row.get("language"),
    "file_deleted_at": row.get("file_deleted_at"),
    "created_at": row.get("created_at"),
    "finished_at": row.get("finished_at"),
  }
  if viewer.get("is_admin"):
    item["user_id"] = str(row["user_id"])
  return item
