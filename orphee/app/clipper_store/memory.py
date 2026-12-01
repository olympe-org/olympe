"""Source statuses, and the in-memory copy of running analyses that feeds the live stream."""
from datetime import datetime, timezone
from typing import Optional


PENDING     = "pending"
DOWNLOADING = "downloading"
ANALYZING   = "analyzing"
ANALYZED    = "analyzed"
FAILED      = "failed"
CANCELLED   = "cancelled"
EXPIRED     = "expired"
ACTIVE_STATUSES = {PENDING, DOWNLOADING, ANALYZING}


# Tracked steps (`steps` column), in the order used to describe a retry. thumbnails, proxy_720p and
# verify are not critical: they never fail the analysis. verify comes last because it reads the
# contents after recalibration, thumbnails and offset.
ALL_STEPS = (
  "download", "lowres_audio", "gemini", "whisper", "recalibrate", "thumbnails", "proxy_720p", "verify",
)


# Running sources, source_id -> dict, for the live stream and the "one analysis per user" check.
_sources: dict[str, dict] = {}


def _put(source: dict) -> None:
  _sources[source["source_id"]] = source


def get_source(source_id: str) -> Optional[dict]:
  return _sources.get(source_id)


def update_source_memory(source_id: str, **kwargs) -> Optional[dict]:
  source = _sources.get(source_id)
  if not source:
    return None
  kwargs["updated_at"] = datetime.now(timezone.utc).isoformat()
  source.update(kwargs)
  return source


def drop_source_memory(source_id: str) -> None:
  _sources.pop(source_id, None)


def _blank_step() -> dict:
  return {"status": "pending", "started_at": None, "finished_at": None, "error_code": None, "message": None}


def _now_iso() -> str:
  return datetime.now(timezone.utc).isoformat()
