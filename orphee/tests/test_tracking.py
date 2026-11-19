"""Suivi unifié (routers/tracking.py) — même enveloppe pour téléchargement,
analyse et rendu, sérialisation sûre (datetime/UUID réels), statut en
direct des téléchargements sur la file, propriété (404), visibilité."""
import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app import montage_store, task_queue
from app.routers import tracking
from app.routers import video as video_router

pytestmark = pytest.mark.asyncio

USER = {"id": "u1", "is_admin": False}
ADMIN = {"id": "admin", "is_admin": True}
NOW = datetime.now(timezone.utc)


def _async(value):
  async def f(*a, **kw):
    return value
  return f


def _job(status="pending", **extra):
  return {"id": uuid.uuid4(), "user_id": uuid.UUID(int=1), "title": "x", "status": status, "error": None,
          "created_at": NOW, "updated_at": NOW, **extra}


@pytest.fixture
def owner_is_u1():
  """Propriétaire des jobs simulés (user_id = UUID(int=1))."""
  return {"id": str(uuid.UUID(int=1)), "is_admin": False}


async def test_download_envelope_merges_live_progress_status(monkeypatch, owner_is_u1):
  """orphee_jobs.status reste 'pending' tout du long pour un job sur la file :
  le statut en direct vient de orphee_tasks.progress."""
  monkeypatch.setattr(video_router, "db_get_job", _async(_job()))
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity",
                      _async({"progress": {"status": "downloading", "message": "Téléchargement en cours..."}}))
  event = await tracking.load("download", "job-1", owner_is_u1)
  assert (event["kind"], event["status"], event["phase"], event["message"]) == (
    "download", "running", "downloading", "Téléchargement en cours...",
  )
  json.dumps(event)  # datetime/UUID réels convertis


async def test_download_without_progress_keeps_db_status(monkeypatch, owner_is_u1):
  monkeypatch.setattr(video_router, "db_get_job", _async(_job()))
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async(None))
  event = await tracking.load("download", "job-1", owner_is_u1)
  assert (event["status"], event["phase"]) == ("queued", "pending")


async def test_failed_download_exposes_a_catalogue_error(monkeypatch, owner_is_u1):
  monkeypatch.setattr(video_router, "db_get_job", _async(_job("failed", error="Vidéo indisponible")))
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async(None))
  event = await tracking.load("download", "job-1", owner_is_u1)
  assert event["error"] == {"code": "DOWNLOAD_FAILED", "message": "Vidéo indisponible"}


async def test_someone_elses_item_is_a_404(monkeypatch):
  monkeypatch.setattr(video_router, "db_get_job", _async(_job()))
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async(None))
  with pytest.raises(HTTPException) as exc:
    await tracking.load("download", "job-1", USER)
  assert exc.value.status_code == 404
  assert (await tracking.load("download", "job-1", ADMIN))["kind"] == "download"


async def test_unknown_kind_is_a_404():
  with pytest.raises(HTTPException) as exc:
    await tracking.load("upload", "x", USER)
  assert exc.value.status_code == 404


def _render(**extra):
  return {"id": uuid.uuid4(), "user_id": "u1", "batch_id": uuid.uuid4(), "scene_id": uuid.uuid4(), "moment_id": None,
          "previous_render_id": None, "status": "rendering", "progress": 0.42, "message": "Rendu de la vidéo...",
          "error": None, "warnings": [], "created_at": NOW, "updated_at": NOW, **extra}


async def test_render_envelope_has_progress_and_no_cost(monkeypatch):
  monkeypatch.setattr(montage_store, "get_render", _async(_render()))
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async({"status": "running", "attempt": 1, "max_attempts": 3}))
  for user in (USER, ADMIN):
    event = await tracking.load("render", "r1", user)
    assert (event["status"], event["phase"], event["progress"]) == ("running", "rendering", 0.42)
    dumped = json.dumps(event)
    assert "cost" not in dumped and "token" not in dumped
  assert "task" not in (await tracking.load("render", "r1", USER))["data"]
  assert (await tracking.load("render", "r1", ADMIN))["data"]["task"]["attempt"] == 1


async def test_analysis_envelope_uses_the_source_view(monkeypatch):
  source = {"user_id": "u1", "status": "analyzing", "steps": {"download": {"status": "done"}}, "message": "Analyse...",
            "error": None, "updated_at": NOW}
  monkeypatch.setattr(tracking, "current_source_view", _async((source, {"source_id": "s1", "moments": []})))
  event = await tracking.load("analysis", "s1", USER)
  assert (event["status"], event["phase"], event["data"]["source_id"]) == ("running", "analyzing", "s1")
  assert 0 < event["progress"] < 1


@pytest.mark.parametrize("kind,phase,expected", [
  ("download", "done", "done"), ("analysis", "analyzed", "done"), ("analysis", "expired", "failed"),
  ("render", "queued", "queued"), ("render", "preparing", "running"), ("render", "cancelled", "cancelled"),
])
async def test_common_status_mapping(kind, phase, expected):
  assert tracking.common_status(kind, phase) == expected


async def test_stream_emits_until_the_terminal_state(monkeypatch):
  states = iter([_render(status="rendering"), _render(status="rendering", progress=0.9), _render(status="done", progress=1.0,
                 output_path="/x", duration_seconds=3)])
  monkeypatch.setattr(montage_store, "get_render", lambda rid: _async(next(states))())
  monkeypatch.setattr(tracking.task_event_bus, "wait_for_change", _async(None))
  events = [json.loads(e.removeprefix("data: ")) async for e in tracking._events("render", "r1", USER)]
  assert [e["status"] for e in events] == ["running", "running", "done"]
  assert events[-1]["data"]["video"]["file_url"].endswith("/file")
