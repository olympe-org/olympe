"""What the front check of 1 December asked for: library tabs and counters, share filter, download
limits (total duration, passages), failed renders for administrators, error codes, status page.

Real database (migrations up to 95); yt-dlp is replaced."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app import auth, config, downloads, service_status, task_queue
from app.main import app
from app.routers import status as status_router
from app.services import download_pipeline, yt_dlp
from app.videos import shares
from conftest import db_execute
from test_videos_api import _ago, _job, _render

URL = "https://www.youtube.com/watch?v=abcdefghijk"
INSTAGRAM = "https://www.instagram.com/reel/abc/"


# ── Pure ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,seconds", [("90", 90), ("01:30", 90), ("09:00:00", 32400), ("1:2:3:4", None),
                                          ("abc", None), ("-5", None), ("inf", None), ("nan", None), ("", None)])
def test_a_passage_start_is_read_or_refused(text, seconds):
  assert downloads.passage_start(text) == seconds


def test_what_a_download_weighs_in_the_total():
  assert downloads.counted_seconds(None, None, 125.4, 3600) == 126
  assert downloads.counted_seconds(None, None, None, 3600) == 3600       # unknown: the longest allowed
  assert downloads.counted_seconds(600, 0, None, 3600) == 600
  assert downloads.counted_seconds(600, 100, 160, 3600) == 60            # only what exists


@pytest.mark.parametrize("platform,duration,needed", [("youtube", 3600, False), ("youtube", 3601, True),
                                                      ("youtube", None, True), ("instagram", None, False)])
def test_when_a_passage_is_required(platform, duration, needed):
  assert downloads.needs_passage(platform, duration, 3600) is needed


# ── Download limits ──────────────────────────────────────────────────────────

@pytest.fixture
def source(monkeypatch):
  found = {"duration": 3000}

  async def info(url):
    return {"title": "Ma vidéo", "duration": found["duration"], "thumbnail": None, "channel": "c", "webpage_url": url}

  monkeypatch.setattr(yt_dlp, "get_video_info", info)
  return found


def _post(api, url=URL, **body):
  return api.post("/jobs/download", json={"url": url, **body})


async def _jobs(user):
  return await db_execute("SELECT status, dl_counted_seconds FROM orphee_jobs WHERE user_id = %s", (user["id"],))


async def test_the_downloads_queued_or_running_total_three_hours_at_most(api, db_user, source):
  db_user["is_admin"] = True                                       # administrators are not exempt
  for _ in range(3):
    assert _post(api).status_code == 201                           # 9000 s
  refused = _post(api, start_time="0", duration=1801)
  assert refused.status_code == 409
  detail = refused.json()["detail"]
  assert detail["code"] == "DOWNLOAD_TOTAL_DURATION_REACHED"
  assert (detail["limit_seconds"], detail["active_seconds"], detail["requested_seconds"]) == (10800, 9000, 1801)
  assert _post(api, start_time="0", duration=1800).status_code == 201     # exactly three hours
  assert len(await _jobs(db_user)) == 4
  await db_execute("UPDATE orphee_jobs SET status = 'done' WHERE user_id = %s", (db_user["id"],))
  assert _post(api).status_code == 201                                    # finished ones no longer count


async def test_an_unknown_duration_and_an_older_row_count_as_the_longest_video(api, db_user, source):
  source["duration"] = None
  assert _post(api, INSTAGRAM).status_code == 201
  await db_execute("UPDATE orphee_jobs SET dl_counted_seconds = NULL WHERE user_id = %s", (db_user["id"],))
  assert _post(api, INSTAGRAM).status_code == 201
  assert _post(api, INSTAGRAM).status_code == 201
  assert _post(api, INSTAGRAM).json()["detail"]["active_seconds"] == 10800


@pytest.mark.parametrize("body,code", [
  ({"start_time": "09:00:00", "duration": 10}, "PASSAGE_OUT_OF_RANGE"),
  ({"start_time": "19", "duration": 10}, "PASSAGE_OUT_OF_RANGE"),
  ({"start_time": "0", "duration": 3601}, "PASSAGE_TOO_LONG"),
  ({"start_time": "0", "duration": 0}, "PASSAGE_INVALID"),
  ({"start_time": "0", "duration": -7200}, "PASSAGE_INVALID"),
  ({"start_time": "midi", "duration": 10}, "PASSAGE_INVALID"),
])
async def test_a_passage_that_cannot_be_is_refused_at_once(api, db_user, source, body, code):
  source["duration"] = 19
  answer = _post(api, **body)
  assert answer.status_code == 400 and answer.json()["detail"]["code"] == code
  assert await _jobs(db_user) == []


async def test_a_queued_passage_past_the_end_is_never_downloaded_nor_retried(monkeypatch):
  seen = {}

  async def never(*args, **kwargs):
    raise AssertionError("rien ne doit être téléchargé")

  async def failure(job_id, user_id, error, *_, will_retry=False, **__):
    seen.update(message=download_pipeline._user_error(error), will_retry=will_retry)

  async def no_job(job_id):
    return None

  monkeypatch.setattr(yt_dlp, "download", never)
  monkeypatch.setattr(download_pipeline, "_handle_pipeline_failure", failure)
  monkeypatch.setattr(download_pipeline, "db_get_job", no_job)
  error = await download_pipeline.run_download_pipeline(
    str(uuid.uuid4()), str(uuid.uuid4()), URL, "09:00:00", 10, 19, retry_possible=True)
  assert error.permanent and not seen["will_retry"] and "passage" in seen["message"]


async def test_the_limits_are_published_and_only_two_sites_advertised(api, db_user):
  body = api.get("/montage/config").json()
  assert body["download"]["max_total_seconds"] == 10800 and body["download"]["max_full_seconds"] == 3600
  assert [s["id"] for s in body["supported_sources"]] == ["youtube", "twitch"]


async def test_the_probe_says_what_each_tool_requires(api, db_user, monkeypatch):
  async def info(url, apply_proxy=True):
    return {"title": "t", "duration": 700, "thumbnail": None, "channel_name": None, "audio_tracks": [], "is_live": False}

  monkeypatch.setattr(yt_dlp, "get_source_info", info)
  monkeypatch.setattr(config, "DOWNLOAD_MAX_FULL_SECONDS", 600)
  from app.routers import clipper
  monkeypatch.setattr(clipper, "DOWNLOAD_MAX_FULL_SECONDS", 600)
  body = api.post("/clipper/probe", json={"url": URL}).json()
  assert body["requires_range"] is False and body["download_requires_range"] is True


# ── Library ──────────────────────────────────────────────────────────────────

async def test_the_origin_and_share_filters_and_the_counters_of_the_whole_library(api, db_user):
  montage = await _render(db_user, "Montage", pinned=True)
  recent = await _job(db_user, "Récent", finished=_ago(hours=1))
  old = await _job(db_user, "Ancien", finished=_ago(40))
  gone = await _job(db_user, "Parti", finished=_ago(hours=2), file_state="expired", with_file=False)
  await shares.create_share(db_user["id"], "download", recent, "7d")
  await shares.create_share(db_user["id"], "download", gone, "7d")                  # its file is gone
  revoked = await _render(db_user, "Révoqué")
  await shares.create_share(db_user["id"], "render", revoked, "7d")
  await shares.revoke_share(revoked)
  expired = await _render(db_user, "Expiré")
  await shares.create_share(db_user["id"], "render", expired, "24h")
  await db_execute("UPDATE orphee_video_shares SET expires_at = now() - interval '1 hour' WHERE video_id = %s", (expired,))

  everything = {"all": 6, "clip": 0, "montage": 3, "download": 3, "pinned": 1, "shared": 1}
  first = api.get("/videos", params={"limit": 1}).json()
  assert first["counts"] == everything and first["total"] == 6 and len(first["items"]) == 1
  for params, ids in (({"origin": "download"}, {recent, old, gone}), ({"origin": "montage"}, {montage, revoked, expired}),
                      ({"origin": "clip"}, set()), ({"shared": "true"}, {recent})):
    body = api.get("/videos", params=params).json()
    assert {i["id"] for i in body["items"]} == ids and body["total"] == len(ids), params
    assert body["counts"] == everything
  assert api.get("/videos", params={"shared": "false"}).json()["total"] == 5
  period = api.get("/videos", params={"created_after": _ago(10).isoformat(), "origin": "download"}).json()
  assert period["total"] == 2 and period["counts"] == {**everything, "all": 5, "download": 2}


async def test_the_old_video_cannot_be_regenerated_while_its_regeneration_runs(api, db_user):
  old = await _job(db_user, "Parti", file_state="expired", with_file=False)
  item = api.get(f"/videos/{old}").json()
  assert item["can_regenerate"] and item["regenerate_url"]
  new = str((await db_execute(
    "INSERT INTO orphee_jobs (user_id, title, status, previous_job_id) VALUES (%s, 'Parti', 'pending', %s) RETURNING id",
    (db_user["id"], old)))[0]["id"])
  item = api.get(f"/videos/{old}").json()
  assert item["regenerated_id"] == new and not item["can_regenerate"] and item["regenerate_url"] is None
  await db_execute("UPDATE orphee_jobs SET status = 'failed' WHERE id = %s", (new,))
  assert api.get(f"/videos/{old}").json()["can_regenerate"]          # a failed attempt can be made again


# ── Administration ───────────────────────────────────────────────────────────

async def test_an_administrator_lists_an_accounts_failed_renders(api, db_user):
  render = await _render(db_user, "Raté", with_file=False)
  await db_execute("UPDATE orphee_montage_renders SET status = 'failed', title = NULL, error = 'Le rendu vidéo a échoué.', "
                   "error_code = 'RENDER_FAILED' WHERE id = %s", (render,))
  await _render(db_user, "Réussi")
  url = f"/admin/users/{db_user['id']}/renders/failed"
  db_user["is_admin"] = True
  body = api.get(url).json()
  assert body["total"] == 1
  (item,) = body["items"]
  assert (item["id"], item["title"], item["error"], item["error_code"]) == (render, "Lot", "Le rendu vidéo a échoué.", "RENDER_FAILED")
  assert item["relaunched_id"] is None and item["retry"] == {
    "method": "POST", "url": f"/admin/users/{db_user['id']}/renders/{render}/retry"}
  videos = api.get(f"/admin/users/{db_user['id']}/videos", params={"origin": "montage"}).json()
  assert videos["counts"] == {"all": 1, "clip": 0, "montage": 1, "download": 0, "pinned": 0}
  db_user["is_admin"] = False
  assert api.get(url).json()["detail"]["code"] == "ADMIN_ONLY"


async def test_refusals_carry_a_code(api, db_user):
  kept = await _job(db_user)
  assert api.post(f"/jobs/{kept}/regenerate").json()["detail"]["code"] == "VIDEO_FILE_PRESENT"
  render = await _render(db_user)
  assert api.post(f"/montage/videos/{render}/regenerate").json()["detail"]["code"] == "VIDEO_FILE_PRESENT"
  assert api.post(f"/montage/renders/{render}/cancel").json()["detail"]["code"] == "RENDER_NOT_ACTIVE"
  db_user["features"] = []
  answer = api.post("/clipper/sources", json={"url": URL})
  assert answer.status_code == 403 and answer.json()["detail"]["code"] == "CLIPPER_NOT_ENABLED"


async def test_a_taken_username_has_a_code_on_creation_and_on_change(api, db_user):
  db_user["is_admin"] = True
  name = f"project-test-{uuid.uuid4().hex[:10]}"
  created = api.post("/admin/users", json={"username": name, "password": "motdepasse1"}).json()
  try:
    again = api.post("/admin/users", json={"username": name, "password": "motdepasse1"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "USERNAME_TAKEN"
    renamed = api.patch(f"/admin/users/{db_user['id']}", json={"username": name})
    assert renamed.status_code == 409 and renamed.json()["detail"]["code"] == "USERNAME_TAKEN"
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (created["id"],))


# ── Service status ───────────────────────────────────────────────────────────

async def test_a_test_queue_counts_nowhere_and_fifteen_minutes_of_waiting_degrade(db_user):
  status_router.clear_cache()
  await service_status.heartbeat(["clipper", "video"])
  before = (await service_status.public_view())["queue_length"]
  elsewhere = f"dbgq-{uuid.uuid4().hex[:8]}"

  async def waiting(queue, task_type, minutes, due="now()"):
    task = await task_queue.enqueue_task(task_type, queue, str(db_user["id"]), {})
    await db_execute(f"UPDATE orphee_tasks SET created_at = now() - make_interval(mins => %s), run_at = {due} WHERE id = %s",
                     (minutes, task))
    return task

  try:
    await waiting(elsewhere, "dummy_task", 60 * 24 * 13, "now() - interval '13 days'")
    await waiting(elsewhere, "video_download", 60, "now() - interval '1 hour'")
    states = await service_status.check()
    assert states["queue"] == states["download"] == "operational"
    assert (await service_status.public_view())["queue_length"] == before
    task = await waiting("video", "video_download", 14)
    assert (await service_status.check())["download"] == "operational"
    # put back for lack of a slot: `run_at` moved, the wait did not
    await db_execute("UPDATE orphee_tasks SET created_at = now() - interval '16 minutes', "
                     "run_at = now() + interval '5 seconds' WHERE id = %s", (task,))
    states = await service_status.check()
    assert states["queue"] == states["download"] == "degraded"
    assert (await service_status.public_view())["queue_length"] == before + 1
    # a retry waiting for its turn has not been waiting since it was created
    await db_execute("UPDATE orphee_tasks SET attempt = 1 WHERE id = %s", (task,))
    assert (await service_status.check())["download"] == "operational"
  finally:
    await db_execute("DELETE FROM orphee_tasks WHERE user_id = %s", (db_user["id"],))
    await db_execute("DELETE FROM orphee_service_heartbeats")
