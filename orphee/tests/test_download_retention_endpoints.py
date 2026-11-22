"""Plain downloads: an expired file gives 410 plus "regenerate", regeneration from the original URL and
extract, and playback protected from expiry. Database, queue and network are simulated."""
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import admin_settings, media_tokens, task_queue
from app.auth import require_auth
from app.projects import service as projects_service
from app.routers import video as video_router
from app.services import yt_dlp
from app.storage import paths, retention

ME = "11111111-1111-1111-1111-111111111111"
JOB_ID = "22222222-2222-2222-2222-222222222222"
USER = {"id": ME, "username": "me", "is_admin": False, "max_jobs": 20}


def _async(value):
  async def f(*a, **kw):
    return value
  return f


def _file_token(job_id=JOB_ID, user_id=ME):
  """A download's signed playback URL (POST /videos/{id}/play-url)."""
  return media_tokens.create_media_token(user_id, media_tokens.KIND_JOB_FILE, job_id, 1, 0)[0]


def _job(**overrides):
  return {"id": JOB_ID, "user_id": ME, "title": "Mon extrait", "status": "done", "file_state": "available",
          "source_url": "https://youtu.be/abc", "dl_start_time": "00:01:00", "dl_duration": 45, **overrides}


@pytest.fixture
def api(monkeypatch, storage_base):
  state = {"job": _job(), "inserted": [], "enqueued": [], "touched": [], "active": None, "project": None}
  app = FastAPI()
  app.include_router(video_router.router, prefix="/jobs")
  app.dependency_overrides[require_auth] = lambda: USER
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr(video_router, "get_job", lambda job_id: None)
  monkeypatch.setattr(video_router, "db_get_job", lambda job_id: _async(dict(state["job"]))())
  monkeypatch.setattr(video_router, "db_get_active_job_for_user", lambda uid: _async(state["active"])())
  monkeypatch.setattr(yt_dlp, "get_video_info", _async({"title": "Vidéo", "duration": 600}))
  monkeypatch.setattr(retention, "touch_job_download", lambda job_id: state["touched"].append(job_id) or _async(None)())
  monkeypatch.setattr(media_tokens, "load_token_user", _async({"id": ME, "token_version": 0, "is_admin": False}))
  monkeypatch.setattr(projects_service, "resolve_launch_project", lambda user, project_id: _async(state["project"] if project_id else None)())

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
  response = client.get(f"/jobs/{JOB_ID}/download?token={_file_token()}", headers={"Range": "bytes=0-9"})
  assert response.status_code == 206 and len(response.content) == 10 and state["touched"] == [JOB_ID]
  assert response.headers["content-disposition"].startswith("inline")


def test_the_same_signed_url_downloads_with_download_1_and_refuses_other_tokens(api):
  state, client = api
  _write_final()
  token = _file_token()
  assert client.get(f"/jobs/{JOB_ID}/download?token={token}&download=1").headers["content-disposition"].startswith("attachment")
  other_job = "44444444-4444-4444-4444-444444444444"
  assert client.get(f"/jobs/{JOB_ID}/download?token={_file_token(other_job)}").status_code == 403      # a token for another resource
  render_token = media_tokens.create_media_token(ME, media_tokens.KIND_RENDER_FILE, JOB_ID, 1, 0)[0]
  assert client.get(f"/jobs/{JOB_ID}/download?token={render_token}").status_code == 403                 # a token for another use
  assert client.get(f"/jobs/{JOB_ID}/download?token=n-importe-quoi").status_code == 403
  assert client.get(f"/jobs/{JOB_ID}/download").status_code == 401                                      # ni jeton ni JWT


@pytest.mark.parametrize("file_state", ["expired", "evicted", "deleted"])
def test_an_expired_download_answers_410_with_the_regenerate_action(api, file_state):
  state, client = api
  state["job"] = _job(file_state=file_state)
  response = client.get(f"/jobs/{JOB_ID}/download?token={_file_token()}")
  detail = response.json()["detail"]
  assert response.status_code == 410 and detail["code"] == "VIDEO_FILE_EXPIRED" and detail["file_status"] == file_state
  assert f"/videos/{JOB_ID}/regenerate" in detail["action"]


def test_regenerate_relaunches_the_same_url_and_extract_and_links_the_old_job(api):
  state, client = api
  state["job"] = _job(file_state="expired")
  response = client.post(f"/jobs/{JOB_ID}/regenerate")
  assert response.status_code == 201
  (job_id, user_id, title, url, start, duration, previous, project_id, _thumbnail), = state["inserted"]
  assert (user_id, title, url, start, duration, previous, project_id) == (ME, "Mon extrait", "https://youtu.be/abc", "00:01:00", 45, JOB_ID, None)
  assert state["enqueued"][0]["payload"]["url"] == "https://youtu.be/abc" and response.json()["job_id"] == job_id


def test_regenerate_is_refused_while_the_file_is_still_there_or_for_someone_else(api):
  state, client = api
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 409        # the file is still there
  state["job"] = _job(file_state="expired", user_id="33333333-3333-3333-3333-333333333333")
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 404
  state["job"] = _job(file_state="expired", source_url=None)
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 409        # an old row without a kept URL
  assert state["enqueued"] == []


def test_a_new_download_keeps_what_was_asked_so_it_can_be_regenerated_later(api):
  state, client = api
  response = client.post("/jobs/download", json={"url": "https://youtu.be/zzz", "start_time": "00:00:10", "duration": 30})
  assert response.status_code == 201
  (_, _, _, url, start, duration, previous, project_id, thumbnail), = state["inserted"]
  assert (url, start, duration, previous, project_id) == ("https://youtu.be/zzz", "00:00:10", 30, None, None)


def test_the_regeneration_cannot_be_forged_from_the_request(api):
  state, client = api
  client.post("/jobs/download?previous_job_id=" + JOB_ID, json={"url": "https://youtu.be/zzz"})
  assert state["inserted"][0][6] is None


def test_a_download_launched_from_a_project_is_attached_to_it_and_keeps_the_platform_thumbnail(api, monkeypatch):
  state, client = api
  state["project"] = {"id": "55555555-5555-5555-5555-555555555555"}
  monkeypatch.setattr(yt_dlp, "get_video_info", _async({"title": "Vidéo", "duration": 600, "thumbnail": "https://img.example/t.jpg"}))
  response = client.post("/jobs/download", json={"url": "https://youtu.be/zzz", "project_id": "55555555-5555-5555-5555-555555555555"})
  assert response.status_code == 201
  args = state["inserted"][0]
  assert args[7] == "55555555-5555-5555-5555-555555555555" and args[8] == "https://img.example/t.jpg"


def test_an_unknown_or_archived_project_refuses_the_launch_before_any_write(api, monkeypatch):
  state, client = api

  async def refuse(user, project_id):
    from app.projects.constants import PROJECT_ARCHIVED
    from app.services.clipper_errors import ClipperError
    raise ClipperError(PROJECT_ARCHIVED, "Ce projet est archivé.")

  monkeypatch.setattr(projects_service, "resolve_launch_project", refuse)
  response = client.post("/jobs/download", json={"url": "https://youtu.be/zzz", "project_id": "x"})
  assert response.status_code == 409 and response.json()["detail"]["code"] == "PROJECT_ARCHIVED"
  assert state["inserted"] == [] and state["enqueued"] == []


def test_a_regeneration_stays_in_the_project_of_the_original_download(api):
  state, client = api
  state["job"] = _job(file_state="expired", project_id="55555555-5555-5555-5555-555555555555")
  assert client.post(f"/jobs/{JOB_ID}/regenerate").status_code == 201
  assert state["inserted"][0][7] == "55555555-5555-5555-5555-555555555555"


def test_deleting_the_file_keeps_the_row_and_marks_it_deleted(api, monkeypatch):
  state, client = api
  _write_final()
  marked = []
  monkeypatch.setattr(retention, "mark_job_file_deleted", lambda job_id, st, reason: marked.append((job_id, st, reason)) or _async(None)())
  response = client.delete(f"/jobs/{JOB_ID}/file")
  assert response.status_code == 200 and response.json()["file_status"] == "deleted"
  assert marked == [(JOB_ID, "deleted", "user_deleted")] and not os.path.exists(paths.job_final_path(ME, JOB_ID))
  state["job"] = _job(file_state="deleted")
  assert client.delete(f"/jobs/{JOB_ID}/file").status_code == 409
