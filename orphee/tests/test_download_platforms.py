"""TikTok in H.264; Instagram's whole video when its duration is unknown, within limits; and a
source address that is not an identifier. Real database and ffmpeg; yt-dlp is replaced."""
import asyncio
import os
import re
import subprocess
import time
import uuid

import psutil
import pytest

from app import config, job_store, task_queue, video_download_task_handler as handler
from app.main import app
from app.services import yt_dlp
from app.services import download_pipeline
from app.services.clipper_errors import map_download_error, map_read_error
from app.storage import paths, reservations
from conftest import db_execute
from test_download_ready_and_passage import _video, quiet  # noqa: F401
from patching import patch_package

REEL = "https://www.instagram.com/reel/DNETgEtKHdk/"
TIKTOK = "https://www.tiktok.com/@nasa/video/7700397098994273549"
YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"


def test_no_clipper_route_fails_on_an_address_that_is_not_an_identifier(api):
  tried = 0
  for route in app.routes:
    path = getattr(route, "path", "")
    if not path.startswith("/clipper/") or not re.search(r"\{(source|moment)_id\}", path):
      continue
    for method in route.methods - {"HEAD", "OPTIONS"}:
      url = re.sub(r"\{[a-z_]+\}", "undefined", path)
      answer = api.request(method, url, json={} if method in ("POST", "PATCH", "PUT") else None)
      assert answer.status_code < 500, (method, path, answer.status_code)
      tried += 1
  assert tried >= 10
  assert api.get("/clipper/sources/undefined").status_code == 404


# ── TikTok ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url,options,expected", [
  (TIKTOK, {"best_height": 1080}, "h264 first"), ("https://vm.tiktok.com/abc/", {"best_height": 720}, "h264 first"),
  (YOUTUBE, {"best_height": 1080}, "bv*+ba/b"), (REEL, {"best_height": 1080}, "bv*+ba/b"),
  (TIKTOK, {"audio_only": True}, "bestaudio/best"),
])
async def test_only_a_tiktok_video_asks_for_h264_first(monkeypatch, tmp_path, url, options, expected):
  commands = []

  async def run(cmd, job_id, label=None):
    commands.append(cmd)
    return 1, b"ERROR: stop"

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", run)
  with pytest.raises(RuntimeError):
    await yt_dlp.download("j", url, str(tmp_path), apply_proxy=False, **options)
  selector = commands[0][commands[0].index("--format") + 1]
  if expected == "h264 first":
    assert selector.startswith("b[vcodec^=h264][format_note!*=?watermarked]/")
    assert selector.endswith("/bv*+ba/b")                      # a video without H.264 still downloads
  else:
    assert selector == expected


# ── Instagram, unknown duration ──────────────────────────────────────────────

def _info(monkeypatch, duration=None):
  async def info(url):
    return {"title": "Reel", "duration": duration, "thumbnail": None, "channel": "c", "webpage_url": url}

  monkeypatch.setattr(yt_dlp, "get_video_info", info)


def _post(api, url=REEL, **body):
  return api.post("/jobs/download", json={"url": url, **body})


def test_only_instagram_accepts_a_whole_video_of_unknown_duration(api, monkeypatch):
  _info(monkeypatch)
  assert _post(api).status_code == 201
  for url in (YOUTUBE, TIKTOK, "https://www.twitch.tv/videos/1", "https://notinstagram.com/reel/x"):
    answer = _post(api, url)
    assert answer.status_code == 400
    assert answer.json()["detail"] == {"code": "RANGE_REQUIRED", "action": "Indique un début et une durée.",
                                       "message": "Cette vidéo dépasse 1 h, ou sa durée est inconnue."}


def test_a_known_long_instagram_video_is_still_refused_and_half_a_passage_too(api, monkeypatch):
  _info(monkeypatch, duration=4000)
  assert _post(api).json()["detail"]["code"] == "RANGE_REQUIRED"
  half = _post(api, start_time="00:00:01")
  assert half.status_code == 400 and half.json()["detail"]["code"] == "PASSAGE_INCOMPLETE"


async def _launched(api, monkeypatch, quality="720p"):
  _info(monkeypatch)
  job_id = _post(api, quality=quality).json()["job_id"]
  (task,) = await db_execute("SELECT * FROM orphee_tasks WHERE related_entity_id = %s", (job_id,))
  assert task["payload"]["unknown_duration"] is True
  return job_id, task["payload"]


async def _pipeline(payload):
  return await download_pipeline.run_download_pipeline(
    payload["job_id"], payload["user_id"], payload["url"], None, None, None, payload["quality"])


def _downloads(monkeypatch, seconds=6):
  async def download(job_id, url, folder, on_line=None, audio_only=False, **options):
    path = os.path.join(folder, "a.mp4")
    _video(path, [("green", seconds)])
    if audio_only:
      subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", path, "-vn", path[:-1] + "3"], check=True)
      os.remove(path)
      path = path[:-1] + "3"
    return path, False

  monkeypatch.setattr(yt_dlp, "download", download)


@pytest.mark.parametrize("quality", ["720p", "audio"])
async def test_the_measured_duration_is_stored_and_used_everywhere(api, monkeypatch, db_user, quality):
  _downloads(monkeypatch)
  counted = []

  async def metrics(duration_seconds, clips_used):
    counted.append(duration_seconds)

  monkeypatch.setattr(download_pipeline, "db_increment_metrics", metrics)
  job_id, payload = await _launched(api, monkeypatch, quality)
  assert await _pipeline(payload) is None
  job = await job_store.db_get_job(job_id)
  assert (job["status"], job["duration_seconds"], job["error"]) == ("done", 6, None) and counted == [6]
  item = api.get(f"/videos/{job_id}").json()
  assert item["duration_seconds"] == 6 and item["status"] == "ready"
  (user,) = await db_execute("SELECT total_duration_seconds FROM orphee_users WHERE id = %s", (db_user["id"],))
  assert user["total_duration_seconds"] == 6
  assert api.get("/me/stats?period=all").json()["downloads"] == {"total": 1}
  if quality != "audio":
    assert os.path.isfile(paths.job_thumbnail_path(str(db_user["id"]), job_id))


def _assert_refused(error, job, user_id, text):
  assert job["status"] == "failed" and text in job["error"] and error.permanent is True
  assert not os.path.exists(paths.job_dir(user_id, str(job["id"])))             # the file is deleted


async def test_a_video_measured_over_the_limit_is_refused_and_deleted(api, monkeypatch, db_user):
  _downloads(monkeypatch)
  job_id, payload = await _launched(api, monkeypatch)
  monkeypatch.setattr(config, "DOWNLOAD_MAX_FULL_SECONDS", 3)
  error = await _pipeline(payload)
  _assert_refused(error, await job_store.db_get_job(job_id), str(db_user["id"]), "ne peut pas être téléchargée en entier")


def _endless_download(monkeypatch, megabytes: int):
  """A real process tree, like yt-dlp starting ffmpeg: the child writes, then never ends."""
  children = []

  async def download(job_id, url, folder, **options):
    target = os.path.join(folder, "a.mp4.part")
    process = await asyncio.create_subprocess_exec(
      "sh", "-c", f"dd if=/dev/zero of='{target}' bs=1048576 count={megabytes} 2>/dev/null; sleep 60 & wait",
      stdout=asyncio.subprocess.PIPE)
    job_store.register_process(job_id, process)
    await asyncio.sleep(0.3)
    children.extend(psutil.Process(process.pid).children())
    await process.communicate()
    return target, False

  monkeypatch.setattr(yt_dlp, "download", download)
  return children


@pytest.mark.parametrize("limit,value,megabytes,text", [
  ("DOWNLOAD_UNKNOWN_MAX_MB", 2, 4, "trop lourde"), ("DOWNLOAD_UNKNOWN_TIMEOUT_SECONDS", 1, 1, "trop de temps"),
])
async def test_a_download_past_the_size_or_time_limit_is_stopped_with_its_children(
    api, monkeypatch, db_user, limit, value, megabytes, text):
  children = _endless_download(monkeypatch, megabytes)
  job_id, payload = await _launched(api, monkeypatch)
  monkeypatch.setattr(config, limit, value)
  started = time.monotonic()
  error = await _pipeline(payload)
  assert time.monotonic() - started < 10
  _assert_refused(error, await job_store.db_get_job(job_id), str(db_user["id"]), text)
  assert children
  _, alive = psutil.wait_procs(children, timeout=3)
  assert not [p for p in alive if p.status() != psutil.STATUS_ZOMBIE]
  assert job_store.get_processes(job_id) == []


@pytest.mark.parametrize("permanent", [True, False])
async def test_the_worker_reserves_the_size_limit_and_does_not_retry_a_refusal(api, monkeypatch, permanent):
  job_id, payload = await _launched(api, monkeypatch)
  reserved = []

  def estimate(policy, minutes):
    return 1

  class Stop(Exception):
    pass

  from contextlib import asynccontextmanager

  @asynccontextmanager
  async def reservation(lease, kind, needed):
    reserved.append(needed)
    yield

  async def pipeline(*args, **kwargs):
    await job_store.db_update_job_status(job_id, "failed", error="m")
    error = download_pipeline.TechnicalError("technique")
    error.permanent = permanent
    return error

  async def yes(*args, **kwargs):
    return True

  monkeypatch.setattr(reservations, "estimate_download", estimate)
  monkeypatch.setattr(reservations, "reservation", reservation)
  monkeypatch.setattr(handler, "run_download_pipeline", pipeline)
  monkeypatch.setattr(handler, "record_pi_download_outcome", yes)
  for name in ("circuit_breaker_may_proceed", "acquire_resource_slot", "release_resource_slot"):
    patch_package(monkeypatch, task_queue, name, yes)
  with pytest.raises(task_queue.TaskBusinessFailure) as failure:
    await handler.handle_video_download({"payload": payload}, task_queue.TaskLease(str(uuid.uuid4()), "w", 1))
  assert reserved == [2 * config.DOWNLOAD_UNKNOWN_MAX_MB * 1024 * 1024]
  assert failure.value.error_kind == (task_queue.PERMANENT if permanent else task_queue.TRANSIENT)


@pytest.mark.parametrize("read", [map_read_error, map_download_error])
def test_an_empty_instagram_answer_says_to_try_again(read):
  error = read("yt-dlp a échoué : ERROR: [Instagram] DNETgEtKHdk: Instagram sent an empty media response. Check if "
               "this post is accessible in your browser without being logged-in. If it is not, then use --cookies")
  assert error.code == "PLATFORM_BLOCKED"
  assert error.message == "Instagram n'a pas renvoyé la vidéo. Réessaie dans quelques instants."
