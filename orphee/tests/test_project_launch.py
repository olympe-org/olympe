"""Launches attached to a project (optional `project_id`): clipper analysis, render, batch, relaunch.
The project is checked BEFORE any write (credit, row, task); a launch without a project behaves exactly
as before. Database, queue and network are simulated."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import admin_settings, clipper_store, task_queue
from app.auth import require_auth
from app.main import app
from app.montage.limits import SceneLimits
from app.projects import service as projects_service
from app.projects.constants import PROJECT_ARCHIVED, PROJECT_NOT_FOUND
from app.routers import clipper as clipper_router
from app.services import budget, yt_dlp
from app.services.clipper_errors import ClipperError

import montage_store_fake
from montage_fixtures import clip, scene
from patching import patch_package

ME = "11111111-1111-1111-1111-111111111111"
PROJECT = "55555555-5555-5555-5555-555555555555"
USER = {"id": ME, "username": "u", "is_admin": False, "features": ["clipper"], "max_jobs": 5}
MOMENT_ID = "66666666-6666-6666-6666-666666666666"


def _async(value):
  async def f(*a, **kw):
    return value
  return f


# ── Analyse clipper ─────────────────────────────────────────────────────────

@pytest.fixture
def analysis(monkeypatch):
  state = {"created": [], "attached": [], "enqueued": [], "launches": 0, "project": {"id": PROJECT}}
  api = FastAPI()
  api.include_router(clipper_router.router, prefix="/clipper")
  api.dependency_overrides[require_auth] = lambda: USER

  async def resolve(user, project_id):
    if project_id is None:
      return None
    if state["project"] is None:
      raise ClipperError(PROJECT_NOT_FOUND, "Projet introuvable.")
    if state["project"] == "archived":
      raise ClipperError(PROJECT_ARCHIVED, "Ce projet est archivé.")
    return state["project"]

  async def create_source(**kw):
    state["created"].append(kw)
    return {"source_id": "src-1", "url": kw["url"], "platform": kw["platform"], "title": kw["title"], "status": "pending",
            "created_at": "2026-11-19T10:00:00Z", "duration_seconds": kw["duration_seconds"]}

  async def attach(project, source, start, end):
    state["attached"].append((project["id"], source["id"], source["thumbnail_url"], start, end))

  async def launch(user_id):
    state["launches"] += 1

  async def enqueue(**kw):
    state["enqueued"].append(kw)
    return "task-1"

  info = {"title": "Un stream", "duration": 600, "thumbnail": "https://img.example/t.jpg", "is_live": False, "webpage_url": "https://youtu.be/x",
          "channel_id": "UC1", "channel_name": "Chaîne", "audio_tracks": []}
  monkeypatch.setattr(projects_service, "resolve_launch_project", resolve)
  monkeypatch.setattr(projects_service, "attach_analysis", attach)
  monkeypatch.setattr(budget, "assert_launch_allowed", _async(None))
  patch_package(monkeypatch, clipper_store, "db_get_active_source_for_user", _async(None))
  patch_package(monkeypatch, clipper_store, "db_get_quota_and_remaining", _async({"remaining": 200}))
  patch_package(monkeypatch, clipper_store, "db_record_launch", launch)
  patch_package(monkeypatch, clipper_store, "create_source", create_source)
  patch_package(monkeypatch, clipper_store, "update_source", _async(None))
  monkeypatch.setattr(yt_dlp, "get_source_info", _async(info))
  patch_package(monkeypatch, task_queue, "enqueue_task", enqueue)
  return state, TestClient(api)


def test_an_analysis_launched_from_a_project_is_attached_to_it(analysis):
  state, client = analysis
  response = client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=abc", "start": 10, "end": 200, "project_id": PROJECT})
  assert response.status_code == 201
  assert state["created"][0]["project_id"] == PROJECT
  assert state["attached"] == [(PROJECT, "src-1", "https://img.example/t.jpg", 10.0, 200.0)]
  assert len(state["enqueued"]) == 1
  assert state["created"][0]["analysis_credits"] == 8                       # 190 s = 4 minutes, 2 credits each


def test_an_analysis_without_a_project_behaves_as_before(analysis):
  state, client = analysis
  assert client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=abc"}).status_code == 201
  assert state["created"][0]["project_id"] is None and state["attached"] == []


@pytest.mark.parametrize("project,status,code", [(None, 404, "PROJECT_NOT_FOUND"), ("archived", 409, "PROJECT_ARCHIVED")])
def test_an_unknown_or_archived_project_refuses_the_analysis_before_any_credit_or_write(analysis, project, status, code):
  state, client = analysis
  state["project"] = project
  response = client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=abc", "project_id": PROJECT})
  assert response.status_code == status and response.json()["detail"]["code"] == code
  assert state["launches"] == 0 and state["created"] == [] and state["enqueued"] == []


# ── Rendu, lot, relance ─────────────────────────────────────────────────────

@pytest.fixture
def montage(monkeypatch, no_regeneration_guard):
  store = montage_store_fake.install(monkeypatch)
  state = {"user": {"id": "u1", "is_admin": False, "username": "u"}, "enqueued": [], "project": {"id": PROJECT}, "task": None}

  async def resolve(user, project_id):
    if project_id is None:
      return None
    if state["project"] is None:
      raise ClipperError(PROJECT_NOT_FOUND, "Projet introuvable.")
    return state["project"]

  async def enqueue(**kw):
    state["enqueued"].append(kw)
    return "task-1"

  async def moment(moment_id):
    return {"id": moment_id, "user_id": "u1", "source_id": "s1", "platform": "youtube", "channel_id": "UC1", "channel_name": "C",
            "audio_language_used": "fr", "url": "https://youtu.be/x", "publish_title": "T"}

  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr("app.routers.montage_renders.load_limits", _async(SceneLimits()))
  monkeypatch.setattr(projects_service, "resolve_launch_project", resolve)
  patch_package(monkeypatch, task_queue, "enqueue_task", enqueue)
  patch_package(monkeypatch, clipper_store, "db_get_moment_for_montage", moment)
  monkeypatch.setattr(budget, "assert_ai_spend_allowed", _async(None))
  app.dependency_overrides[require_auth] = lambda: state["user"]
  yield store, state, TestClient(app)
  app.dependency_overrides.clear()


def _scene():
  return scene(clips=[clip(10, 20, source_type="moment")])


def test_a_render_launched_from_a_project_is_attached_to_it_and_its_batch(montage):
  store, state, client = montage
  body = client.post("/montage/renders", json={"scene": _scene(), "project_id": PROJECT}).json()
  assert body["project_id"] == PROJECT
  assert store.renders[body["id"]]["project_id"] == PROJECT and store.batches[body["batch_id"]]["project_id"] == PROJECT


def test_a_render_without_a_project_has_no_project(montage):
  store, _, client = montage
  assert client.post("/montage/renders", json={"scene": _scene()}).json()["project_id"] is None


def test_an_unknown_project_refuses_the_render_before_any_write(montage):
  store, state, client = montage
  state["project"] = None
  response = client.post("/montage/renders", json={"scene": _scene(), "project_id": PROJECT})
  assert response.status_code == 404 and response.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
  assert store.renders == {} and store.batches == {} and store.scenes == {} and state["enqueued"] == []


def test_a_batch_attaches_all_its_renders_to_the_project(montage):
  store, state, client = montage
  items = [{"moment_id": MOMENT_ID, "scene": _scene()} for _ in range(2)]
  body = client.post("/montage/batches", json={"source_id": "s1", "items": items, "project_id": PROJECT}).json()
  assert body["project_id"] == PROJECT and {r["project_id"] for r in body["renders"]} == {PROJECT}
  state["project"] = None
  refused = client.post("/montage/batches", json={"source_id": "s1", "items": items, "project_id": PROJECT})
  assert refused.status_code == 404 and len(store.renders) == 2


def test_a_retry_stays_in_the_project_of_the_original_render(montage):
  store, state, client = montage
  first = client.post("/montage/renders", json={"scene": _scene(), "project_id": PROJECT}).json()
  store.renders[first["id"]].update(status="failed")
  state["project"] = None                                  # the project is gone since: the relaunch does not re-check it
  retried = client.post(f"/montage/renders/{first['id']}/retry", json={}).json()
  assert retried["project_id"] == PROJECT
