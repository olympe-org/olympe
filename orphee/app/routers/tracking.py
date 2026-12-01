"""Unified tracking: ONE mechanism for the front whatever the work: a plain download (`download`), a
clipper analysis (`analysis`), a montage render (`render`), or preparing an expired source (`source_files`).

- GET /tracking/{kind}/{id}         current state (polling);
- GET /tracking/{kind}/{id}/stream  SSE, one event per change, closed after the final state;
- GET /tracking/active              MY active and recent (24 h) tasks, every kind, with the title,
                                    `project_id` and `result_url` on top;
- GET /tracking/stream              ONE SSE stream for all my tasks (creation, progress, end), with the
                                    same envelope as `/active`.

Stream authentication: the front reads SSE with `fetch` + `ReadableStream` and an
`Authorization: Bearer <JWT>` header (NOT `EventSource`, which cannot send headers). There is no token in the URL.

The same envelope everywhere (see orphee/docs/montage_scene_v1.md):
{kind, id, status, phase, progress, message, error, updated_at, step, queue, eta_seconds, data}
- status: queued | running | done | failed | cancelled (common to all kinds);
- phase:  the kind's own detailed status (e.g. "downloading", "rendering");
- step, queue, eta_seconds: a readable step, the queue position and a time estimate (tracking_progress.py);
- data:   the kind's own full view (analysis: the detected contents...).
An id from another account is a 404 (its existence is not revealed)."""
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator, Awaitable, Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from .. import clipper_store, config, media_tokens, montage_store, task_queue, tracking_feed, tracking_history, tracking_progress
from ..api_models import ApiModel
from ..auth import require_auth
from ..clipper_views import FILES_EXPIRED_MESSAGE, FILES_PREPARING_MESSAGE, current_source_view
from ..download_views import current_job, job_view
from ..montage.views import render_view
from ..montage_task_handler import RELATED_ENTITY_TYPE as RENDER_ENTITY
from ..task_events import bus as task_event_bus
from ..storage import retention

router = APIRouter()

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
TERMINAL = {DONE, FAILED, CANCELLED}
DOWNLOAD_FAILED = "DOWNLOAD_FAILED"

_STATUS_MAP = {
  "download": {"pending": QUEUED, "downloading": RUNNING, "processing": RUNNING},
  "analysis": {"pending": QUEUED, "downloading": RUNNING, "analyzing": RUNNING, "analyzed": DONE, "expired": FAILED},
  "render": {"preparing": RUNNING, "rendering": RUNNING},
  # Files of a source: `preparing` while they are being rebuilt; `expired` means nothing is running.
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


def download_progress(job: dict) -> Optional[float]:
  """0..1, None while unknown. A finished download is complete."""
  if job["status"] == "done":
    return 1.0
  return job.get("progress")


async def _download(item_id: str, user: dict, signer: Optional[media_tokens.MediaSigner]) -> Optional[Snapshot]:
  job = await current_job(item_id)
  if job is None:
    return None
  error = {"code": DOWNLOAD_FAILED, "message": job["error"]} if job.get("error") else None
  return Snapshot(str(job["user_id"]), job["status"], download_progress(job), job.get("message"), error,
                  job.get("updated_at"), job_view(job))


async def _analysis(item_id: str, user: dict, signer: Optional[media_tokens.MediaSigner]) -> Optional[Snapshot]:
  found = await current_source_view(item_id, user["is_admin"], signer)
  if found is None:
    return None
  source, view = found
  error = {"code": source.get("error_code"), "message": source["error"]} if source.get("error") else None
  return Snapshot(str(source["user_id"]), source["status"], analysis_progress(source.get("steps") or {}),
                  source.get("message"), error, source.get("updated_at"), view)


async def _render(item_id: str, user: dict, signer: Optional[media_tokens.MediaSigner]) -> Optional[Snapshot]:
  render = await montage_store.get_render(item_id)
  if render is None:
    return None
  task = await task_queue.get_latest_task_for_entity(RENDER_ENTITY, item_id) if user["is_admin"] else None
  view = render_view(render, user["is_admin"], task, signer=signer)
  if not view.get("thumbnail_url") and render["status"] in ("queued", "preparing", "rendering"):
    try:
      view["thumbnail_url"] = await tracking_history.source_thumbnail(item_id, signer)
    except Exception as e:  # noqa: BLE001 - a picture never breaks tracking
      print(f"[tracking] miniature de source illisible render={item_id} : {e}")
  return Snapshot(str(render["user_id"]), render["status"], view["progress"], render.get("message"), view["error"],
                  render.get("updated_at"), view)


async def _source_files(item_id: str, user: dict, signer: Optional[media_tokens.MediaSigner]) -> Optional[Snapshot]:
  source = await clipper_store.db_get_source_json_safe(item_id)
  if source is None:
    return None
  state = retention.source_files_state(source)
  message = {"preparing": FILES_PREPARING_MESSAGE, "expired": FILES_EXPIRED_MESSAGE}.get(state)
  error = {"code": "SOURCE_FILES_EXPIRED", "message": FILES_EXPIRED_MESSAGE} if state == "expired" else None
  data = {"source_id": item_id, "files_state": state, "files_available": state == "ready",
          "proxy_ready": state == "ready" and bool(source.get("proxy_path"))}
  return Snapshot(str(source["user_id"]), state, None, message, error, source.get("updated_at"), data)


_LOADERS: dict[str, Callable[[str, dict, Optional[media_tokens.MediaSigner]], Awaitable[Optional[Snapshot]]]] = {
  "download": _download, "analysis": _analysis, "render": _render, "source_files": _source_files,
}
_KINDS_WITH_THUMBNAILS = ("analysis", "render")


async def load(kind: str, item_id: str, user: dict, signer: Optional[media_tokens.MediaSigner] = None) -> dict:
  """The tracking envelope. `signer` signs thumbnails (created here for the kinds that have them, if missing)."""
  loader = _LOADERS.get(kind)
  if loader is None:
    raise HTTPException(status_code=404, detail=f"Type de suivi inconnu : '{kind}' (download, analysis, render, source_files).")
  if signer is None and kind in _KINDS_WITH_THUMBNAILS:
    signer = await media_tokens.signer_for(user)
  snapshot = await loader(item_id, user, signer)
  if snapshot is None or snapshot.owner_id != str(user["id"]):
    raise HTTPException(status_code=404, detail="Élément introuvable.")
  extras = await tracking_progress.describe(
    kind, item_id, common_status(kind, snapshot.phase), snapshot.phase, snapshot.progress, snapshot.data)
  return jsonable_encoder({**envelope(kind, item_id, snapshot), **extras})


# ── My tasks (every kind) ────────────────────────────────────────────────────

async def _feed_envelope(item: dict, user: dict, signer: media_tokens.MediaSigner) -> Optional[dict]:
  """The item's tracking envelope plus `title`, `project_id` and `result_url`; None if it vanished
  between the listing and the read."""
  try:
    envelope = await load(item["kind"], str(item["id"]), user, signer)
  except HTTPException:
    return None
  project_id = str(item["project_id"]) if item.get("project_id") else None
  return {
    **envelope, "title": item.get("title"), "project_id": project_id,
    "result_url": tracking_feed.result_url(item["kind"], envelope["id"], project_id, envelope["status"]),
  }


async def _feed(user: dict, since: datetime) -> list[dict]:
  items = await tracking_feed.list_items(str(user["id"]), since, config.TRACKING_ACTIVE_MAX_ITEMS)
  signer = await media_tokens.signer_for(user)
  envelopes = [await _feed_envelope(item, user, signer) for item in items]
  return [e for e in envelopes if e is not None]


@router.get("/active")
async def get_active_tasks(user: dict = Depends(require_auth)):
  """My active tasks and those finished less than `recent_hours` (24 h) ago, every kind (`download`,
  `analysis`, `render`, `source_files`), active ones first.

  Each item is the envelope of `GET /tracking/{kind}/{id}` plus `title`, `project_id` and `result_url`
  (a front link to the result once the task succeeded)."""
  now = datetime.now(timezone.utc)
  return {
    "items": await _feed(user, now - timedelta(hours=config.TRACKING_RECENT_HOURS)),
    "recent_hours": config.TRACKING_RECENT_HOURS, "server_time": now,
  }


FEED_KEEPALIVE_SECONDS = 15.0
FEED_CLOCK_MARGIN = timedelta(seconds=5)  # a row written just before the previous read is never missed


def _sse(events: AsyncGenerator[str, None]) -> StreamingResponse:
  return StreamingResponse(events, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _feed_events(user: dict) -> AsyncGenerator[str, None]:
  """A `data: {envelope}` event for each active task on connection, then for each creation, progress or end.

  A task is only sent again when its envelope changed; an SSE comment every ~15 s keeps the connection open through proxies."""
  last: dict[tuple[str, str], dict] = {}
  since = datetime.now(timezone.utc)
  last_sent = time.monotonic()
  yield ": connected\n\n"
  while True:
    tick = datetime.now(timezone.utc)
    seen: set[tuple[str, str]] = set()
    for envelope in await _feed(user, since - FEED_CLOCK_MARGIN):
      key = (envelope["kind"], envelope["id"])
      seen.add(key)
      if last.get(key) != envelope:
        last[key] = envelope
        last_sent = time.monotonic()
        yield f"data: {json.dumps(envelope, ensure_ascii=False)}\n\n"
    for gone in set(last) - seen:  # left the window: stop talking about them
      del last[gone]
    since = tick
    if time.monotonic() - last_sent >= FEED_KEEPALIVE_SECONDS:
      last_sent = time.monotonic()
      yield ": keepalive\n\n"
    await task_event_bus.wait_for_change()


@router.get("/stream")
async def stream_tasks(user: dict = Depends(require_auth)):
  """ONE SSE stream for all my tasks: my active ones on connection, then each creation, progress and end,
  with the same envelope as `GET /tracking/active`. Read with `fetch` + `Authorization` (see the module docstring)."""
  return _sse(_feed_events(user))


class HistoryItem(ApiModel):
  id: str
  kind: Literal["analysis", "download", "render"]
  title: Optional[str] = None
  thumbnail_url: Optional[str] = None
  status: Literal["done", "failed"]
  result: Optional[dict] = None
  processing_seconds: Optional[float] = None
  finished_at: datetime
  credits_refunded: Optional[bool] = None
  project_id: Optional[str] = None
  video_id: Optional[str] = None


class HistoryPage(ApiModel):
  total: int
  items: list[HistoryItem]


@router.get("/history", response_model=HistoryPage)
async def get_history(period: Literal["all", "today", "week"] = Query("all"), limit: int = Query(20, ge=1, le=100),
                      offset: int = Query(0, ge=0), user: dict = Depends(require_auth)):
  """My tasks ended in the last 7 days, successes and failures, newest first (cancelled ones excluded).
  `today`: since midnight (Paris); `week`: since Monday."""
  signer = await media_tokens.signer_for(user)
  return await tracking_history.history(str(user["id"]), period, limit, offset, datetime.now(timezone.utc), signer)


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
  await load(kind, item_id, user)  # an immediate 404 rather than an empty stream
  return _sse(_events(kind, item_id, user))
