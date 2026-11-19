"""Téléchargements simples : fichier expiré -> 410 + « régénérer », régénération
depuis l'URL et l'extrait d'origine, lecture protégée de l'expiration. Base,
file et réseau simulés."""
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import admin_settings, task_queue
from app.auth import require_auth
from app.routers import video as video_router
from app.services import yt_dlp
from app.services.email import create_download_token
from app.storage import paths, quota, retention

ME = "11111111-1111-1111-1111-111111111111"
JOB_ID = "22222222-2222-2222-2222-222222222222"
USER = {"id": ME, "username": "me", "is_admin": False, "max_jobs": 20}


def _async(value):
  async def f(*a, **kw):
    return value
  return f


def _job(**overrides):
  return {"id": JOB_ID, "user_id": ME, "title": "Mon extrait", "status": "done", "file_state": "available",
          "source_url": "https://youtu.be/abc", "dl_start_time": "00:01:00", "dl_duration": 45, **overrides}


@pytest.fixture
def api(monkeypatch, storage_base):
  state = {"job": _job(), "inserted": [], "enqueued": [], "touched": [], "active": None}
  app = FastAPI()
  app.include_router(video_router.router, prefix="/jobs")
  app.dependency_overrides[require_auth] = lambda: USER
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr(video_router, "get_job", lambda job_id: None)
  monkeypatch.setattr(video_router, "db_get_job", lambda job_id: _async(dict(state["job"]))())
  monkeypatch.setattr(video_router, "db_get_active_job_for_user", lambda uid: _async(state["active"])())
  monkeypatch.setattr(yt_dlp, "get_video_info", _async({"title": "Vidéo", "duration": 600}))
  monkeypatch.setattr(retention, "touch_job_download", lambda job_id: state["touched"].append(job_id) or _async(None)())

  async def insert(*args):
    state["inserted"].append(args)
  monkeypatch.setattr(video_router, "db_insert_job", insert)

  async def enqueue(**kw):
    state["enqueued"].append(kw)
    return "task-1"
  monkeypatch.setattr(task_queue, "enqueue_task", enqueue)
  return state, TestClient(app)


def _write_final(content=bytes(range(100))):
  path = paths.job_final_path(ME, JOB_ID)
  os.makedirs(os.path.dirname(path))
  open(path, "wb").write(content)


def test_an_available_download_is_served_with_range_and_protected_from_expiry(api):
  state, client = api
  _write_final()
  response = client.get(f"/jobs/{JOB_ID}/download?token={create_download_token(JOB_ID)}", headers={"Range": "bytes=0-9"})
  assert response.status_code == 206 and len(response.content) == 10 and state["touched"] == [JOB_ID]


@pytest.mark.parametrize("file_state", ["expired", "evicted", "deleted"])
def test_an_expired_download_answers_410_with_the_regenerate_action(api, file_state):
  state, client = api
  state["job"] = _job(file_state=file_state)
  for url in (f"/jobs/{JOB_ID}/download?token={create_download_token(JOB_ID)}", f"/jobs/{JOB_ID}/share-link"):
    response = client.get(url)
    detail = response.json()["detail"]
    assert response.status_code == 410 and detail["code"] == "VIDEO_FILE_EXPIRED" and detail["file_status"] == file_state
    assert f"/jobs/{JOB_ID}/regenerate" in detail["action"]


def test_regenerate_relaunches_the_same_url_and_extract_and_links_the_old_job(api):
  state, client = api
  state["job"] = _job(file_state="expired")
  response = client.post(f"/jobs/{JOB_ID}/regenerate")
  assert response.status_code == 201
  (job_id, user_id, title, url, start, duration, previous), = state["inserted"]
  assert (user_id, title, url, start, duration, previous) == (ME, "Mon extrait", "https://youtu.be/abc", "00:01:00", 45, JOB_ID)
  assert state["enqueued"][0]["payload"]["url"] == "https://youtu.be/abc" and response.json()["job_id"] == job_id


def test_regenerate_is_refused_while_the_file_is_still_there_or_for_someone_else(api):
  state, client = api
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 409        # fichier toujours là
  state["job"] = _job(file_state="expired", user_id="33333333-3333-3333-3333-333333333333")
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 404
  state["job"] = _job(file_state="expired", source_url=None)
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 409        # ancienne ligne sans URL conservée
  assert state["enqueued"] == []


def test_a_new_download_keeps_what_was_asked_so_it_can_be_regenerated_later(api):
  state, client = api
  response = client.post("/jobs/download", json={"url": "https://youtu.be/zzz", "start_time": "00:00:10", "duration": 30})
  assert response.status_code == 201
  (_, _, _, url, start, duration, previous), = state["inserted"]
  assert (url, start, duration, previous) == ("https://youtu.be/zzz", "00:00:10", 30, None)


def test_the_regeneration_cannot_be_forged_from_the_request(api):
  state, client = api
  client.post("/jobs/download?previous_job_id=" + JOB_ID, json={"url": "https://youtu.be/zzz"})
  assert state["inserted"][0][-1] is None
