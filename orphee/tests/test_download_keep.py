"""No download file is removed because of a NUMBER. What remains: the retention duration, the
storage quota per account (never during the first 24 h), pins, and the disk protections.

Real database and real pipeline; yt-dlp is replaced, the disk usage is simulated."""
import os

import pytest

from app import admin_settings, task_queue
from app.services import ffmpeg
from app.services import yt_dlp
from app.services import download_pipeline
from app.storage import cleaner, fsops, paths, quota, reservations, retention
from app.storage.settings import load_policy
from conftest import db_execute
from patching import patch_package

REAL_RESERVATION = reservations.reservation          # conftest replaces it for the other tests
FILE_BYTES = 1000
GB = 1024 ** 3


@pytest.fixture
def downloads_run(monkeypatch):
  """The real download pipeline with a fake yt-dlp writing FILE_BYTES."""
  async def info(url):
    return {"title": "v", "duration": 60, "thumbnail": None, "channel": None, "webpage_url": url}

  async def download(job_id, url, output_dir, **options):
    path = os.path.join(output_dir, "a.mp4")
    with open(path, "wb") as handle:
      handle.write(b"x" * FILE_BYTES)
    return path, False

  async def nothing(*args, **kwargs):
    return None

  async def dimensions(path):
    return 1280, 720

  monkeypatch.setattr(yt_dlp, "get_video_info", info)
  monkeypatch.setattr(yt_dlp, "download", download)
  monkeypatch.setattr(ffmpeg, "probe_dimensions", dimensions)
  for name in ("send_video_ready", "send_video_failed", "db_increment_metrics", "_take_thumbnail"):
    monkeypatch.setattr(download_pipeline, name, nothing)
  from app.services import email
  patch_package(monkeypatch, email, "send_render_eviction_notice", nothing)


async def _send(api, count):
  """`count` downloads sent together (all accepted before any runs), then all executed."""
  jobs = [api.post("/jobs/download", json={"url": f"https://youtu.be/v{i}"}) for i in range(count)]
  assert [j.status_code for j in jobs] == [201] * count
  ids = [j.json()["job_id"] for j in jobs]
  for job_id in ids:
    (task,) = await db_execute("SELECT payload FROM orphee_tasks WHERE related_entity_id = %s", (job_id,))
    p = task["payload"]
    assert "max_jobs" not in p
    await download_pipeline.run_download_pipeline(job_id, p["user_id"], p["url"], None, None, 60, p["quality"])
  return ids


async def _states(user_id):
  rows = await db_execute("SELECT id::text AS id, status, file_state FROM orphee_jobs WHERE user_id = %s", (user_id,))
  return {r["id"]: (r["status"], r["file_state"]) for r in rows}


def _files(user_id, ids):
  return [os.path.isfile(paths.job_final_path(user_id, i)) for i in ids]


async def _age(job_id, hours):
  await db_execute("UPDATE orphee_jobs SET finished_at = now() - make_interval(hours => %s), last_downloaded_at = NULL WHERE id = %s",
                   (hours, job_id))


async def _quota(user_id, size):
  await db_execute("UPDATE orphee_users SET storage_quota_bytes = %s WHERE id = %s", (size, user_id))


async def test_downloads_sent_together_all_keep_their_file_even_with_max_jobs_at_one(api, db_user, downloads_run):
  user = str(db_user["id"])
  assert db_user["max_jobs"] == 1                                  # the database default
  ids = await _send(api, 5)
  states = await _states(user)
  assert [states[i] for i in ids] == [("done", "available")] * 5 and all(_files(user, ids))
  assert api.get("/videos").json()["total"] == 5


async def test_the_quota_removes_nothing_during_the_first_24_hours(api, db_user, downloads_run):
  user = str(db_user["id"])
  await _quota(user, FILE_BYTES)                                   # room for ONE file, five arrive
  ids = await _send(api, 5)
  assert all(_files(user, ids))
  for hours in (23, 1):
    for job_id in ids:
      await _age(job_id, hours)
    result = await quota.evict_after_batch(user, [])
    assert result.evicted == [] and result.over_quota_bytes == 4 * FILE_BYTES and all(_files(user, ids))
  assert await quota.used_bytes(user) == 5 * FILE_BYTES               # over quota, and tolerated


async def test_an_admin_setting_below_24_hours_does_not_shorten_the_protection(api, db_user, downloads_run, monkeypatch):
  async def effective(key, fallback, as_of=None):
    return 0 if key == "storage_eviction_min_age_hours" else fallback

  monkeypatch.setattr(admin_settings, "get_effective", effective)
  user = str(db_user["id"])
  await _quota(user, FILE_BYTES)
  ids = await _send(api, 3)
  for job_id in ids:
    await _age(job_id, 2)
  assert (await quota.evict_after_batch(user, [])).evicted == [] and all(_files(user, ids))


async def test_after_24_hours_the_quota_removes_the_oldest_files_pinned_ones_included(api, db_user, downloads_run):
  user = str(db_user["id"])
  ids = await _send(api, 4)
  pinned, old, older_recent, recent = ids
  assert api.put(f"/videos/{pinned}/pin").status_code == 200
  await _age(pinned, 100)
  await _age(old, 50)
  await _age(older_recent, 26)
  await _quota(user, 2 * FILE_BYTES)
  result = await quota.evict_after_batch(user, [])
  assert result.evicted == [pinned, old] and result.over_quota_bytes == 0     # the oldest, pin or not
  assert result.pinned == 1
  assert _files(user, ids) == [False, False, True, True]
  states = await _states(user)
  assert len(states) == 4 and states[old] == ("done", "evicted")        # the rows stay
  assert states[pinned] == ("done", "evicted")
  await _quota(user, 1)                                                  # still over: the older one goes too
  second = await quota.evict_after_batch(user, [])
  assert second.evicted == [older_recent] and second.pinned == 0
  assert _files(user, ids) == [False, False, False, True]                # under 24 h: tolerated


async def test_the_retention_duration_still_applies_and_spares_pins(api, db_user, downloads_run):
  user = str(db_user["id"])
  pinned, expired, kept = await _send(api, 3)
  assert api.put(f"/videos/{pinned}/pin").status_code == 200
  await _age(pinned, 49)
  await _age(expired, 49)
  await _age(kept, 47)
  policy = await load_policy()
  rows = await retention.find_expired_jobs(policy.downloads, user_id=user)
  assert [str(r["id"]) for r in rows] == [expired]


async def test_the_disk_protections_hold_while_an_account_is_over_quota_in_its_first_24_hours(
    api, db_user, downloads_run, monkeypatch):
  user = str(db_user["id"])
  await _quota(user, FILE_BYTES)
  ids = await _send(api, 4)
  assert api.put(f"/videos/{ids[0]}/pin").status_code == 200
  policy = await load_policy()

  def disk(percent, total=1000 * GB):
    used = int(total * percent / 100)
    return fsops.DiskUsage(total=total, used=used, free=total - used)

  # Emergency purge (above 75 %): it may look for files, but never takes a recent or pinned one.
  mine = set(ids)
  report = await cleaner.relieve_disk_pressure(policy, disk(80))
  assert report is not None and not mine & {item.id for item in report["result"].items}
  assert all(_files(user, ids))

  # What protects the disk then: no new task starts.
  tasks = []

  async def new_task():
    task_id = await task_queue.enqueue_task("video_download", f"q-{len(tasks)}-{user[:8]}", user, {})
    tasks.append(task_id)
    return task_id

  monkeypatch.setattr(fsops, "disk_usage", lambda *a, **kw: disk(90))              # block threshold (85 %) passed
  assert await reservations.try_reserve(await new_task(), reservations.KIND_DOWNLOAD, 1, policy) is False
  monkeypatch.setattr(fsops, "disk_usage", lambda *a, **kw: disk(60, total=20 * GB))  # 8 GB free, 3 GB margin
  needed = reservations.estimate_download(policy, 60)                              # 60 min: about 2.6 GB
  granted = [await reservations.try_reserve(await new_task(), reservations.KIND_DOWNLOAD, needed, policy) for _ in range(5)]
  assert granted[0] is True and granted[-1] is False and sum(granted) == (8 - 3) * GB // needed
  # A download task in that state waits in the queue (no attempt consumed), and deletes nothing.
  monkeypatch.setattr(fsops, "disk_usage", lambda *a, **kw: disk(90))

  async def quiet(state):
    return None

  monkeypatch.setattr(reservations, "_alert_blocked", quiet)
  lease = task_queue.TaskLease(task_id=await new_task(), worker_id="w", lease_token=1)
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    async with REAL_RESERVATION(lease, reservations.KIND_DOWNLOAD, needed):
      raise AssertionError("la tâche ne doit pas démarrer")
  await db_execute("DELETE FROM orphee_storage_reservations WHERE task_id = ANY(%s::uuid[])", (tasks,))
  states = await _states(user)
  assert all(_files(user, ids)) and [states[i] for i in ids] == [("done", "available")] * len(ids)
