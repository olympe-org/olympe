import os
import subprocess
import uuid

import pytest

from app import clipper_store, job_store, task_queue, video_download_task_handler as handler
from app.routers import video as video_router
from app.storage import quota
from app.services import ffmpeg, yt_dlp
from app.services import download_pipeline
from app.services.clipper_errors import map_read_error
from app.storage import paths
from conftest import db_execute
from test_downloads_lot2 import URL, _launch, source  # noqa: F401
from patching import patch_package

TECHNICAL = "ERROR: [youtube] abcdefghijk: This video is unavailable"


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
  sent = []

  async def nothing(*args, **kwargs):
    return None

  async def failed_mail(*args, **kwargs):
    sent.append(args)

  for name in ("send_video_ready", "db_increment_metrics"):
    monkeypatch.setattr(download_pipeline, name, nothing)
  monkeypatch.setattr(download_pipeline, "send_video_failed", failed_mail)
  monkeypatch.setattr(quota, "evict_after_batch", nothing)
  return sent


# ── 1. The database is the only state ───────────────────────────────────────

async def _other_process_finishes(user_id: str, job_id: str) -> None:
  """What the worker does, seen from the API: a file, and rows in the database. Nothing else."""
  path = paths.job_final_path(user_id, job_id)
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, "wb") as f:
    f.write(b"0" * 5000)
  await db_execute("UPDATE orphee_jobs SET status = 'done', finished_at = now(), file_size_bytes = 5000 WHERE id = %s", (job_id,))
  await db_execute("UPDATE orphee_tasks SET status = 'done' WHERE related_entity_id = %s", (job_id,))


async def test_a_job_created_by_the_api_and_finished_elsewhere_is_served(api, source, db_user):
  job_id = _launch(api).json()["job_id"]
  assert api.get(f"/tracking/download/{job_id}").json()["status"] == "queued"
  await _other_process_finishes(str(db_user["id"]), job_id)
  url = api.post(f"/videos/{job_id}/play-url").json()["url"]
  played = api.get(url, headers={"Range": "bytes=0-99"})
  assert played.status_code == 206, played.text
  assert api.get(url + "&download=1", headers={"Range": "bytes=0-99"}).status_code == 206
  assert api.get(f"/tracking/download/{job_id}").json()["status"] == "done"
  assert api.get("/auth/me").json()["active_jobs"] == []


async def test_deleting_a_finished_download_does_not_say_it_was_cancelled(api, source, db_user, monkeypatch):
  job_id = _launch(api).json()["job_id"]
  await _other_process_finishes(str(db_user["id"]), job_id)
  mails = []

  async def cancelled(*args):
    mails.append(args)

  monkeypatch.setattr(video_router, "send_video_cancelled", cancelled)
  await video_router.cancel_or_delete_job(job_id, await job_store.db_get_job(job_id), by_admin=True)
  assert mails == [] and not os.path.exists(paths.job_dir(str(db_user["id"]), job_id))
  assert await job_store.db_get_job(job_id) is None


async def test_auth_me_and_tracking_follow_the_running_task_and_never_go_back_to_queued(api, source):
  job_id = _launch(api).json()["job_id"]
  assert [j["status"] for j in api.get("/auth/me").json()["active_jobs"]] == ["pending"]
  # What the worker wrote during the real case: a progress alone, without a status.
  await db_execute("UPDATE orphee_tasks SET status = 'running', progress = %s::jsonb WHERE related_entity_id = %s",
                   ('{"status": null, "message": null, "progress": 0.855}', job_id))
  envelope = api.get(f"/tracking/download/{job_id}").json()
  assert (envelope["status"], envelope["phase"], envelope["progress"]) == ("running", "downloading", 0.855)
  assert [j["status"] for j in api.get("/auth/me").json()["active_jobs"]] == ["downloading"]


@pytest.mark.parametrize("db_status,task,expected", [
  ("done", {"status": "running", "progress": {"status": "downloading"}}, "done"),          # stale progress
  ("pending", {"status": "running", "progress": {"status": "done"}}, "downloading"),       # not in the database yet
  ("pending", {"status": "queued", "progress": {"status": "downloading"}}, "pending"),     # waiting for a retry
  ("pending", {"status": "leased", "progress": None}, "pending"),
  ("pending", None, "pending"),
  ("pending", {"status": "running", "progress": {}, "error_kind": "transient", "attempt": 2}, "downloading"),
  ("pending", {"status": "running", "progress": {}, "error_kind": None, "attempt": 1}, "pending"),
])
def test_the_state_shown_for_a_download(db_status, task, expected):
  assert job_store.live_state(db_status, task)[0] == expected


async def test_an_analysis_finished_by_the_worker_is_seen_by_the_api(api, db_user):
  created = await clipper_store.create_source(str(db_user["id"]), URL, URL, "youtube", "t", 60, None, None, None, 0, 60)
  await db_execute("UPDATE orphee_clipper_sources SET status = 'analyzed' WHERE id = %s", (created["source_id"],))
  assert api.get(f"/clipper/sources/{created['source_id']}").json()["status"] == "analyzed"
  assert api.get(f"/clipper/history/{created['source_id']}").status_code == 200
  assert api.post(f"/clipper/sources/{created['source_id']}/cancel").status_code == 409


# ── 2. A passage is never the whole video ───────────────────────────────────

def _video(path: str, parts) -> None:
  """`parts`: [(colour, seconds)] one after the other, with a sound, and few key frames."""
  command = ["ffmpeg", "-loglevel", "error", "-y"]
  for colour, seconds in parts:
    command += ["-f", "lavfi", "-i", f"color=c={colour}:s=320x240:r=25:d={seconds}"]
  total = sum(seconds for _, seconds in parts)
  command += ["-f", "lavfi", "-i", f"sine=d={total}", "-filter_complex",
              "".join(f"[{i}:v]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]",
              "-map", "[v]", "-map", f"{len(parts)}:a", "-c:v", "libx264", "-g", "250", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-shortest", path]
  subprocess.run(command, check=True)


WHOLE = [("red", 5), ("green", 7), ("blue", 7)]       # 19 s; the passage 5 s → 12 s is the green part


def _colour(path: str, at: float) -> str:
  raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{at}", "-i", path, "-frames:v", "1", "-vf", "scale=1:1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], check=True, capture_output=True).stdout
  return ("red", "green", "blue")[max(range(3), key=lambda i: raw[i])]


def _fake_ytdlp(monkeypatch, sections_work: bool):
  """The real yt_dlp.download, with only the process replaced."""
  commands = []

  async def run(cmd, job_id, label=None, on_line=None):
    commands.append(cmd)
    folder = os.path.dirname(cmd[cmd.index("--output") + 1])
    sections = "--download-sections" in cmd
    if sections and not sections_work:
      open(os.path.join(folder, "a.mp4.part"), "w").close()
      return 1, b"ERROR: Error opening input: Connection refused"
    audio = "--extract-audio" in cmd
    made = os.path.join(folder, "made.mp4")
    _video(made, [("green", 9)] if sections else WHOLE)          # a section comes 2 s too long
    if audio:
      subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", made, "-vn", os.path.join(folder, "a.mp3")], check=True)
      os.remove(made)
    return 0, b""

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", run)
  return commands


async def _passage(api, quality="720p", start="00:00:05", duration=7, source_duration=19):
  job_id = _launch(api, quality=quality, start_time=start, duration=duration).json()["job_id"]
  user_id = str((await job_store.db_get_job(job_id))["user_id"])
  error = await download_pipeline.run_download_pipeline(job_id, user_id, URL, start, duration, source_duration, quality)
  return job_id, user_id, error, await job_store.db_get_job(job_id)


@pytest.mark.parametrize("sections_work", [False, True])
@pytest.mark.parametrize("quality", ["720p", "audio"])
async def test_the_served_file_lasts_exactly_the_passage(api, source, monkeypatch, sections_work, quality):
  commands = _fake_ytdlp(monkeypatch, sections_work)
  job_id, user_id, error, job = await _passage(api, quality)
  assert error is None and job["status"] == "done", job["error"]
  assert len(commands) == (1 if sections_work else 2)
  final = paths.job_output_path(user_id, job_id, quality == "audio")
  assert await ffmpeg.probe_duration(final) == pytest.approx(7, abs=0.15)
  assert job["duration_seconds"] == 7
  if quality != "audio":                                          # the right 7 seconds, not just any
    assert [_colour(final, at) for at in (0.0, 3.5, 6.8)] == ["green"] * 3
  served = api.get(api.post(f"/videos/{job_id}/play-url").json()["url"])
  assert served.status_code == 200 and len(served.content) == os.path.getsize(final)


async def test_a_passage_reaching_past_the_end_is_shorter_and_says_so(api, source, monkeypatch):
  _fake_ytdlp(monkeypatch, sections_work=False)
  job_id, user_id, error, job = await _passage(api, start="00:00:15", duration=10)
  assert error is None and job["duration_seconds"] == 4
  assert await ffmpeg.probe_duration(paths.job_final_path(user_id, job_id)) == pytest.approx(4, abs=0.15)


def _assert_failed(user_id, job_id, job):
  assert job["status"] == "failed" and not os.path.exists(paths.job_final_path(user_id, job_id))
  assert "yt-dlp" not in job["error"] and "ERROR" not in job["error"] and "ffmpeg" not in job["error"]


async def test_a_start_after_the_end_fails(api, source, monkeypatch):
  _fake_ytdlp(monkeypatch, sections_work=False)
  job_id, user_id, _, job = await _passage(api, start="00:00:30")
  _assert_failed(user_id, job_id, job)
  assert "dépasse la fin" in job["error"]


async def test_a_cut_that_fails_or_does_not_cut_delivers_nothing(api, source, monkeypatch, quiet):
  _fake_ytdlp(monkeypatch, sections_work=False)

  async def does_not_cut(job_id, path, start, duration, output, **kwargs):
    _video(output, WHOLE)
    return output

  monkeypatch.setattr(ffmpeg, "cut_passage", does_not_cut)
  job_id, user_id, _, job = await _passage(api)
  _assert_failed(user_id, job_id, job)
  assert "découpé" in job["error"] and quiet and quiet[-1][3] == job["error"]        # the mail says the same


@pytest.mark.parametrize("source_duration", [7200, None])
async def test_a_long_or_unknown_source_is_never_downloaded_whole_for_a_passage(api, source, monkeypatch, source_duration):
  commands = _fake_ytdlp(monkeypatch, sections_work=False)
  job_id, user_id, technical, job = await _passage(api, source_duration=source_duration)
  assert len(commands) == 1                                       # no second download without the range
  _assert_failed(user_id, job_id, job)
  assert "Connection refused" in technical                        # kept for the proxy breaker


async def test_the_proxy_breaker_still_reads_the_technical_error(api, source, monkeypatch):
  seen = []

  async def pipeline(job_id, *args, **kwargs):
    await job_store.db_update_job_status(job_id, "failed", error="Message pour la personne")
    return "ERROR: Connection refused"

  async def record(apply_proxy, ok, error_message=None):
    seen.append(error_message)

  async def yes(*args, **kwargs):
    return True

  monkeypatch.setattr(handler, "run_download_pipeline", pipeline)
  monkeypatch.setattr(handler, "record_pi_download_outcome", record)
  for name in ("circuit_breaker_may_proceed", "acquire_resource_slot", "release_resource_slot"):
    patch_package(monkeypatch, task_queue, name, yes)
  job_id = _launch(api).json()["job_id"]
  user_id = str((await job_store.db_get_job(job_id))["user_id"])
  with pytest.raises(task_queue.TaskBusinessFailure):
    await handler._run_video_download({"payload": {"job_id": job_id, "user_id": user_id, "url": URL}},
                                      task_queue.TaskLease(str(uuid.uuid4()), "w", 1))
  assert seen == ["ERROR: Connection refused"]


@pytest.mark.parametrize("proxy,expected", [("", False), ("socks5://pi:1080", True)])
async def test_ffmpeg_uses_the_bridge_only_when_a_proxy_is_configured(monkeypatch, tmp_path, proxy, expected):
  monkeypatch.setenv("YTDLP_PROXY", proxy)
  monkeypatch.setenv("FFMPEG_HTTP_PROXY", "http://privoxy:8118")      # docker-compose always sets it
  commands = []

  async def run(cmd, job_id, label=None):
    commands.append(cmd)
    return 1, b"ERROR: stop"

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", run)
  with pytest.raises(RuntimeError):
    await yt_dlp.download("j", URL, str(tmp_path))
  assert ("ffmpeg_i:-http_proxy http://privoxy:8118" in commands[0]) is expected


# ── 3. Messages ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,code", [
  (TECHNICAL, "SOURCE_UNAVAILABLE"),
  ("ERROR: [youtube] x: Video unavailable", "SOURCE_UNAVAILABLE"),
  ("ERROR: [generic] Unable to download webpage: HTTP Error 404: Not Found (caused by <HTTPError 404>)", "SOURCE_UNAVAILABLE"),
  ("ERROR: [youtube] x: Private video. Sign in if you've been granted access", "SOURCE_PRIVATE"),
  ("ERROR: Unsupported URL: https://example.com/", "SOURCE_UNSUPPORTED"),
  ("ERROR: Sign in to confirm you're not a bot", "PLATFORM_BLOCKED"),
  ("ERROR: Unable to download API page: [Errno 111] Connection refused", "PLATFORM_BLOCKED"),
  ("ERROR: something never seen /app/x.py", "SOURCE_UNSUPPORTED"),
])
def test_reading_errors_become_catalogue_messages(raw, code):
  error = map_read_error(raw)
  assert error.code == code
  for technical in ("yt-dlp", "ERROR", "caused by", "[", "/app/"):
    assert technical not in error.message


@pytest.mark.parametrize("method,path,function", [
  ("post", "/clipper/probe", "get_source_info"), ("get", "/jobs/preview", "get_video_info"),
  ("post", "/jobs/download", "get_video_info"),
])
def test_the_routes_that_read_a_link_never_show_the_technical_text(api, monkeypatch, method, path, function):
  async def broken(*args, **kwargs):
    raise RuntimeError(f"yt-dlp a échoué à lire les infos de la vidéo : {TECHNICAL}")

  monkeypatch.setattr(yt_dlp, function, broken)
  call = {"params": {"url": URL}} if method == "get" else {"json": {"url": URL}}
  answer = getattr(api, method)(path, **call)
  assert answer.status_code == 422
  assert answer.json()["detail"] == {"code": "SOURCE_UNAVAILABLE", "message": "Cette vidéo n'est plus disponible.",
                                     "action": "Vérifie le lien."}
