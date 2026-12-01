"""Regenerating a video: one at a time, one line in the Library at the original's place, removed
together. Real PostgreSQL (see conftest.db_user) and real queue; the platform and the montage
validation are simulated; files live under tmp_path."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import media_tokens, montage_store, task_queue
from app.main import app
from app.routers import montage_renders, video as video_router
from app.routers.admin import require_admin
from app.services import yt_dlp
from app.storage import paths, retention

from conftest import db_execute
from test_videos_api import VIDEO_BYTES, _job, _render

pytestmark = pytest.mark.asyncio


def _ago(days):
  return datetime.now(timezone.utc) - timedelta(days=days)


@pytest.fixture
def client(api, db_user, monkeypatch):
  async def token_user(token):
    return db_user

  async def info(url):                                  # the platform is slow: this is what let two requests through
    await asyncio.sleep(0.3)
    return {"title": "Vidéo", "duration": 60}

  monkeypatch.setattr(media_tokens, "load_token_user", token_user)
  monkeypatch.setattr(yt_dlp, "get_video_info", info)
  return api


async def _expired_job(user, days=20, **kw):
  job_id = await _job(user, finished=_ago(days), **kw)
  await _lose_file(user, "download", job_id)
  return job_id


async def _lose_file(user, kind, video_id, state="expired"):
  if kind == "download":
    path, mark = paths.job_final_path(user["id"], video_id), retention.mark_job_file_deleted
  else:
    path, mark = paths.render_final_path(video_id), retention.mark_render_file_deleted
  if os.path.exists(path):
    os.remove(path)
  await mark(video_id, state, "test")


async def _finish_job(user, job_id):
  """What the worker does when the download succeeds."""
  os.makedirs(os.path.dirname(paths.job_final_path(user["id"], job_id)), exist_ok=True)
  with open(paths.job_final_path(user["id"], job_id), "wb") as f:
    f.write(VIDEO_BYTES)
  await db_execute("UPDATE orphee_jobs SET status = 'done', finished_at = now(), file_size_bytes = 10 WHERE id = %s", (job_id,))
  await db_execute("DELETE FROM orphee_tasks WHERE related_entity_id::text = %s AND status = 'queued'", (job_id,))   # over


async def _set_status(table, row_id, status):
  await db_execute(f"UPDATE {table} SET status = %s WHERE id = %s", (status, row_id))


def _regenerate(client, video_id, code=201):
  response = client.post(f"/videos/{video_id}/regenerate")
  assert response.status_code == code, response.text
  body = response.json()
  return body if code == 201 else body["detail"]


def _list(client, query=""):
  body = client.get(f"/videos{query}").json()
  assert body["total"] == len(body["items"])
  return body["items"]


def _ids(client, query=""):
  return [v["id"] for v in _list(client, query)]


def _one(client, video_id):
  return client.get(f"/videos/{video_id}").json()


async def _copies(video_id, column="previous_job_id", table="orphee_jobs"):
  return await db_execute(f"SELECT id::text, status FROM {table} WHERE {column} = %s", (video_id,))


# ── 1. One regeneration at a time ────────────────────────────────────────────

async def test_two_requests_at_the_same_moment_create_one_copy(client, db_user):
  original = await _expired_job(db_user)
  results = await asyncio.gather(*(video_router.regenerate_job(original, db_user) for _ in range(3)),
                                 return_exceptions=True)
  refused = [r for r in results if isinstance(r, HTTPException)]
  assert len(refused) == 2 and {(r.status_code, r.detail["code"]) for r in refused} == {(409, "REGENERATION_IN_PROGRESS")}
  assert len(await _copies(original)) == 1


async def test_a_second_request_is_refused_while_the_first_is_queued_or_running(client, db_user):
  original = await _expired_job(db_user)
  copy = _regenerate(client, original)["job_id"]
  for status in ("pending", "downloading", "processing"):
    await _set_status("orphee_jobs", copy, status)
    detail = _regenerate(client, original, 409)
    assert (detail["code"], detail["regeneration_id"]) == ("REGENERATION_IN_PROGRESS", copy), status
    assert client.post(f"/jobs/{original}/regenerate").status_code == 409            # the older route too
  assert len(await _copies(original)) == 1


# ── 3. `regenerated_id` ──────────────────────────────────────────────────────

@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
async def test_regenerated_id_never_names_a_failed_or_cancelled_attempt(outcome, client, db_user):
  original = await _expired_job(db_user)
  assert _one(client, original)["regenerated_id"] is None
  first = _regenerate(client, original)["job_id"]
  assert _one(client, original)["regenerated_id"] == first                           # under way
  assert _ids(client) == [original]
  await _set_status("orphee_jobs", first, outcome)
  assert _one(client, original)["regenerated_id"] is None and _list(client)[0]["regenerated_id"] is None
  second = _regenerate(client, original)["job_id"]                                   # allowed again
  assert _one(client, original)["regenerated_id"] == second


# ── 2. One line, at the original's place ─────────────────────────────────────

async def test_the_new_video_takes_the_old_ones_line_at_its_date(client, db_user):
  newer = await _job(db_user, finished=_ago(1))
  original = await _expired_job(db_user, days=20)
  older = await _job(db_user, finished=_ago(30))
  before = _one(client, original)
  assert _ids(client) == [newer, original, older]
  copy = _regenerate(client, original)["job_id"]
  await _finish_job(db_user, copy)

  for query in ("", "?sort=finished_at"):
    assert _ids(client, query) == [newer, copy, older], query
  line = _list(client)[1]
  assert line["created_at"] == before["created_at"] and line["status"] == "ready" and line["regenerated_id"] is None
  assert datetime.fromisoformat(line["finished_at"]) > _ago(0.01)                    # its own: it dates the expiry
  assert datetime.fromisoformat(line["expires_at"]) > datetime.now(timezone.utc) + timedelta(hours=47)
  assert _ids(client, "?status=expired") == []

  old = _one(client, original)                      # old addresses still answer, and say where to go
  assert old["regenerated_id"] == copy and old["status"] == "expired"
  detail = _regenerate(client, original, 409)
  assert (detail["code"], detail["regenerated_id"]) == ("VIDEO_REPLACED", copy)
  refused = client.delete(f"/videos/{original}")    # a stale screen never removes the new video
  assert refused.status_code == 409 and refused.json()["detail"]["regenerated_id"] == copy
  assert copy in _ids(client) and os.path.exists(paths.job_final_path(db_user["id"], copy))


async def test_removing_the_new_video_removes_the_whole_line_for_good(client, db_user):
  original = await _expired_job(db_user, days=20)
  client.post(f"/videos/{original}/share")
  second = _regenerate(client, original)["job_id"]
  await _finish_job(db_user, second)
  await _lose_file(db_user, "download", second)
  third = _regenerate(client, second)["job_id"]                                      # a chain: A, B, C
  await _finish_job(db_user, third)
  token = client.post(f"/videos/{third}/share").json()["token"]
  assert _ids(client) == [third]

  removed = client.delete(f"/videos/{third}")
  assert removed.status_code == 200 and removed.json()["freed_bytes"] == len(VIDEO_BYTES)
  assert _ids(client) == [] and not os.path.exists(paths.job_final_path(db_user["id"], third))
  for video in (original, second, third):
    assert client.get(f"/videos/{video}").status_code == 404
  assert client.get(f"/shared/{token}").status_code == 404
  rows = await db_execute("SELECT removed_at FROM orphee_jobs WHERE user_id = %s", (db_user["id"],))
  assert len(rows) == 3 and all(r["removed_at"] for r in rows)                        # kept for the history
  links = await db_execute("SELECT 1 FROM orphee_video_shares WHERE user_id = %s AND revoked_at IS NULL", (db_user["id"],))
  assert links == []


@pytest.mark.parametrize("running", [False, True])
async def test_removing_a_video_being_regenerated_cancels_the_regeneration(running, client, db_user):
  original = await _expired_job(db_user)
  copy = _regenerate(client, original)["job_id"]
  if running:
    await db_execute("UPDATE orphee_tasks SET status = 'running' WHERE related_entity_id::text = %s", (copy,))
  assert client.delete(f"/videos/{original}").status_code == 200
  task = await task_queue.get_latest_task_for_entity("video_job", copy)
  assert task["cancel_requested"] and task["status"] == ("running" if running else "cancelled")
  await _finish_job(db_user, copy)                      # even if the worker finished before stopping
  assert _ids(client) == [] and client.get(f"/videos/{copy}").status_code == 404


async def test_deleting_the_new_download_does_not_bring_the_old_one_back(client, db_user):
  original = await _expired_job(db_user)
  copy = _regenerate(client, original)["job_id"]
  await _finish_job(db_user, copy)
  assert client.delete(f"/jobs/{copy}").status_code == 200
  assert _ids(client) == []


async def test_deleting_a_failed_attempt_leaves_the_original_in_the_library(client, db_user):
  original = await _expired_job(db_user)
  copy = _regenerate(client, original)["job_id"]
  await db_execute("DELETE FROM orphee_tasks WHERE related_entity_id::text = %s", (copy,))
  await _set_status("orphee_jobs", copy, "failed")
  assert client.delete(f"/jobs/{copy}").status_code == 200
  assert _ids(client) == [original]


async def test_copies_already_made_twice_show_as_one_line_and_leave_together(client, db_user):
  original = await _expired_job(db_user, days=20)
  copies = []
  for age in (2, 1):                                    # as observed: two copies of the same video
    copy = await _job(db_user, finished=_ago(age))
    await db_execute("UPDATE orphee_jobs SET previous_job_id = %s, created_at = %s WHERE id = %s", (original, _ago(age), copy))
    copies.append(copy)
  older, latest = copies
  assert _ids(client) == [latest] and _one(client, older)["regenerated_id"] == latest
  assert _regenerate(client, original, 409)["code"] == "VIDEO_REPLACED"
  assert client.delete(f"/videos/{latest}").status_code == 200
  assert _ids(client) == [] and not any(os.path.exists(paths.job_final_path(db_user["id"], c)) for c in copies)


async def test_a_pinned_copy_made_twice_stays_the_visible_line(client, db_user):
  original = await _expired_job(db_user, days=20)
  pinned = await _job(db_user, finished=_ago(2), pinned=True)
  other = await _job(db_user, finished=_ago(1))
  for copy, age in ((pinned, 2), (other, 1)):
    await db_execute("UPDATE orphee_jobs SET previous_job_id = %s, created_at = %s WHERE id = %s", (original, _ago(age), copy))
  assert _ids(client) == [pinned]                       # else a pin nobody could see or undo


async def test_the_admin_view_of_an_account_shows_the_same_single_line(client, db_user):
  original = await _expired_job(db_user)
  copy = _regenerate(client, original)["job_id"]
  await _finish_job(db_user, copy)
  app.dependency_overrides[require_admin] = lambda: {**db_user, "is_admin": True}
  try:
    items = client.get(f"/admin/users/{db_user['id']}/videos").json()["items"]
  finally:
    await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (db_user["id"],))
  assert [v["id"] for v in items] == [copy]


# ── Renders: regeneration and "retry" share `previous_render_id` ─────────────

@pytest.fixture
def renders(client, db_user, monkeypatch):
  """The real routes up to the new row; the scene's validation is skipped."""
  async def validated(owner, scene, source_id=None):
    await asyncio.sleep(0.3)
    return SimpleNamespace(scene=scene)

  async def nothing(*args, **kwargs):
    return None

  async def enqueue(user, validated_scene, batch_id, moment_id=None, lineage_id=None, previous_render_id=None,
                    existing_scene_id=None, project_id=None):
    scene_id = existing_scene_id or str((await montage_store.create_scene(str(user["id"]), {"v": 2}, lineage_id))["id"])
    return await montage_store.create_render(str(user["id"]), batch_id, scene_id, moment_id, "fr", previous_render_id, project_id)

  monkeypatch.setattr(montage_renders, "_validated", validated)
  monkeypatch.setattr(montage_renders, "_launch_guard", nothing)
  monkeypatch.setattr(montage_renders, "enqueue_render", enqueue)
  return client


async def _expired_render(user, days=40):
  render = await _render(user, finished=_ago(days))
  await _lose_file(user, "render", render)
  return render


async def _finish_render(render_id):
  os.makedirs(paths.render_dir(render_id), exist_ok=True)
  with open(paths.render_final_path(render_id), "wb") as f:
    f.write(VIDEO_BYTES)
  await db_execute("UPDATE orphee_montage_renders SET status = 'done', finished_at = now(), output_path = %s WHERE id = %s",
                   (paths.render_final_path(render_id), render_id))


def _retry(client, render_id, body=None, code=201):
  response = client.post(f"/montage/renders/{render_id}/retry", json=body or {})
  assert response.status_code == code, response.text
  return response.json() if code == 201 else response.json()["detail"]


async def test_a_render_regeneration_is_single_and_takes_the_old_line(renders, db_user):
  original = await _expired_render(db_user)
  other = await _render(db_user, finished=_ago(1))
  results = await asyncio.gather(*(montage_renders.regenerate_video(original, db_user) for _ in range(2)),
                                 return_exceptions=True)
  assert sorted(isinstance(r, HTTPException) for r in results) == [False, True]
  [copy] = await _copies(original, "previous_render_id", "orphee_montage_renders")
  assert _regenerate(renders, original, 409)["regeneration_id"] == copy["id"]
  assert renders.post(f"/montage/videos/{original}/regenerate").status_code == 409
  assert _retry(renders, original, code=409)["code"] == "REGENERATION_IN_PROGRESS"    # same scene: same thing
  assert _one(renders, original)["regenerated_id"] == copy["id"] and _ids(renders) == [other, original]
  created = _one(renders, original)["created_at"]
  await _finish_render(copy["id"])
  assert _ids(renders) == [other, copy["id"]] and _one(renders, copy["id"])["created_at"] == created
  assert _retry(renders, original, code=409)["code"] == "VIDEO_REPLACED"
  assert renders.delete(f"/videos/{copy['id']}").status_code == 200
  assert _ids(renders) == [other]


async def test_retrying_a_failed_regeneration_still_replaces_the_original(renders, db_user):
  original = await _expired_render(db_user)
  failed = _regenerate(renders, original)["id"]
  await _set_status("orphee_montage_renders", failed, "failed")
  assert _one(renders, original)["regenerated_id"] is None
  retried = _retry(renders, failed)["id"]
  assert _one(renders, original)["regenerated_id"] == retried
  assert _regenerate(renders, original, 409)["regeneration_id"] == retried
  assert _retry(renders, failed, code=409)["code"] == "REGENERATION_IN_PROGRESS"
  await _finish_render(retried)
  assert _ids(renders) == [retried]
  assert _retry(renders, failed, code=409)["code"] == "VIDEO_REPLACED"                # no second copy this way


async def test_a_relaunch_meant_to_make_a_second_video_keeps_both(renders, db_user):
  available = await _render(db_user, finished=_ago(3))
  duplicate = _retry(renders, available)["id"]                                        # file still there
  assert _one(renders, available)["regenerated_id"] is None
  await _finish_render(duplicate)
  assert _ids(renders) == [duplicate, available]
  await _lose_file(db_user, "render", available)                                      # expiring later changes nothing
  assert _ids(renders) == [duplicate, available]
  gone = await _expired_render(db_user)
  edited = _retry(renders, gone, {"scene": {"edited": True}})["id"]                   # "modify": another scene
  assert _one(renders, gone)["regenerated_id"] is None
  await _finish_render(edited)
  assert {edited, gone} <= set(_ids(renders))
  assert renders.delete(f"/videos/{edited}").status_code == 200
  assert gone in _ids(renders)
