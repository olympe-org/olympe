"""Plain downloads, lot 2: qualities (MP3 included), progress, several at once, tracking.

The database is real (migration 85), ffmpeg is real; yt-dlp and the network are replaced."""
import os
import subprocess

import pytest

from app import config, downloads, job_store
from app.storage import quota
from app.services import yt_dlp
from app.services import download_pipeline
from app.storage import paths
from conftest import db_execute

URL = "https://www.youtube.com/watch?v=abcdefghijk"


# ── Pure ─────────────────────────────────────────────────────────────────────

def test_progress_of_video_then_audio_never_goes_back_and_stops_before_one():
  progress = downloads.YtDlpProgress()
  lines = ["[info] x: Downloading 1 format(s): 137+140", "[download] Destination: a.f137.mp4",
           "[download]   0.0% of 10MiB", "[download]  50.0% of 10MiB", "[download]  40.0% of ~ 12MiB",
           "[download] 100% of 10MiB in 00:02", "[download] Destination: a.f140.m4a",
           "[download]   0.5% of 1MiB", "[download] 100% of 1MiB"]
  values = [v for v in map(progress.feed, lines) if v is not None]
  assert values == sorted(values) and len(values) == len(set(values))
  assert values[1] == pytest.approx(0.95 * 0.45, abs=0.001) and values[-1] == pytest.approx(0.95)


def test_progress_is_unknown_without_a_percentage():
  progress = downloads.YtDlpProgress()
  assert progress.value is None
  assert progress.feed("[download] Destination: a.mp4") is None and progress.value is None
  assert progress.feed("[download]  10.0% of 10MiB") > 0


@pytest.mark.parametrize("size,expected", [((1920, 1080), "1080p"), ((1080, 1920), "1080p"), ((854, 480), "480p"),
                                           ((None, None), None)])
def test_the_obtained_quality_comes_from_the_short_side_and_is_never_guessed(size, expected):
  assert downloads.obtained_quality(*size) == expected


async def test_the_asked_height_sorts_by_resolution_and_audio_asks_for_an_mp3(monkeypatch, tmp_path):
  commands = []

  async def run(cmd, job_id, label=None, on_line=None):
    commands.append(cmd)
    return 1, b"ERROR: stop here"

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", run)
  for options in ({"best_height": 720}, {"audio_only": True, "audio_quality": "0"}):
    with pytest.raises(RuntimeError):
      await yt_dlp.download("j", URL, str(tmp_path), apply_proxy=False, **options)
  video, audio = commands
  assert video[video.index("--format") + 1] == "bv*+ba/b"
  assert video[video.index("--format-sort") + 1].startswith("res:720,")
  assert "--extract-audio" in audio and audio[audio.index("--audio-quality") + 1] == "0"


# ── API and pipeline ─────────────────────────────────────────────────────────

@pytest.fixture
def source(monkeypatch):
  async def info(url):
    return {"title": "Ma vidéo", "duration": 120, "thumbnail": "https://img.example/t.jpg", "channel": "c",
            "webpage_url": url}

  monkeypatch.setattr(yt_dlp, "get_video_info", info)


def _media(path: str, audio: bool, size="1280x720"):
  inputs = ["-f", "lavfi", "-i", "sine=d=1"]
  if audio:
    command = ["ffmpeg", "-loglevel", "error", "-y", *inputs, path]
  else:
    command = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:d=1:r=10", *inputs,
               "-shortest", path]
  subprocess.run(command, check=True)


@pytest.fixture
def fake_download(monkeypatch):
  """yt-dlp replaced: prints progress lines and produces a real media file."""
  calls = []

  async def download(job_id, url, output_dir, on_line=None, audio_only=False, **options):
    calls.append({"audio_only": audio_only, **options})
    for line in ("[download] Destination: a", "[download]  40.0% of 1MiB"):
      on_line(line)
    path = os.path.join(output_dir, "a.mp3" if audio_only else "a.mp4")
    _media(path, audio_only)
    return path, False

  monkeypatch.setattr(yt_dlp, "download", download)

  async def nothing(*args, **kwargs):
    return None

  for name in ("send_video_ready", "send_video_failed", "db_increment_metrics"):
    monkeypatch.setattr(download_pipeline, name, nothing)
  monkeypatch.setattr(quota, "evict_after_batch", nothing)
  return calls


def _launch(api, **body):
  return api.post("/jobs/download", json={"url": URL, **body})


async def _run(api, quality):
  job = _launch(api, quality=quality).json()
  (task,) = await db_execute("SELECT * FROM orphee_tasks WHERE related_entity_id = %s", (job["job_id"],))
  payload = task["payload"]
  await download_pipeline.run_download_pipeline(
    payload["job_id"], payload["user_id"], URL, None, None, 120, payload["quality"])
  return job["job_id"]


def test_several_downloads_are_queued_with_their_position_and_thumbnail(api, source):
  first, second, third = (_launch(api) for _ in range(3))
  assert [r.status_code for r in (first, second, third)] == [201, 201, 201]
  assert first.json()["requested_quality"] == "1080p" and first.json()["quality"] is None
  seen = {item["id"]: item for item in api.get("/tracking/active").json()["items"]}
  positions = [seen[r.json()["job_id"]]["queue"]["position"] for r in (first, second, third)]
  assert positions == sorted(positions) and len(set(positions)) == 3
  envelope = api.get(f"/tracking/download/{third.json()['job_id']}").json()
  assert envelope["status"] == "queued" and envelope["progress"] is None
  assert envelope["data"]["thumbnail_url"] == "https://img.example/t.jpg"


def test_the_account_limit_is_enforced_with_a_catalogue_error(api, source, monkeypatch):
  monkeypatch.setattr(config, "DOWNLOAD_MAX_ACTIVE_PER_USER", 2)
  assert _launch(api).status_code == 201 and _launch(api).status_code == 201
  refused = _launch(api)
  assert refused.status_code == 409
  detail = refused.json()["detail"]
  assert (detail["code"], detail["limit"], detail["active"]) == ("DOWNLOAD_LIMIT_REACHED", 2, 2)
  assert api.get("/montage/config").json()["download"]["max_active_per_user"] == 2


def test_the_limit_holds_for_simultaneous_requests(api, source, monkeypatch, db_user):
  import asyncio
  monkeypatch.setattr(config, "DOWNLOAD_MAX_ACTIVE_PER_USER", 3)

  async def burst():
    async def one(index):
      try:
        await job_store.db_insert_job(f"00000000-0000-4000-8000-{index:012d}", str(db_user["id"]), "t", max_active=3)
        return True
      except job_store.DownloadLimitReached:
        return False
    return await asyncio.gather(*(one(i) for i in range(10)))

  assert sum(asyncio.run(burst())) == 3


def test_an_unknown_quality_is_refused_and_the_config_lists_them(api, source):
  assert _launch(api, quality="4k").status_code == 422
  offered = api.get("/montage/config").json()["download"]
  assert offered["qualities"] == ["1080p", "720p", "audio"] and offered["max_full_seconds"] == 3600


async def test_a_queued_download_survives_an_api_restart(api, source):
  job_id = _launch(api).json()["job_id"]
  await job_store.db_recover_interrupted_jobs()
  assert (await job_store.db_get_job(job_id))["status"] == "pending"


async def test_a_video_download_reports_the_quality_obtained(api, source, fake_download):
  job_id = await _run(api, "1080p")                      # the source only has 720
  assert fake_download[0]["best_height"] == 1080
  item = api.get(f"/videos/{job_id}").json()
  assert (item["quality"], item["requested_quality"], item["media_type"]) == ("720p", "1080p", "video")
  assert api.get("/videos").json()["items"][0]["quality"] == "720p"
  assert api.get(f"/tracking/download/{job_id}").json()["progress"] == 1.0


async def test_an_mp3_can_be_played_shared_deleted_and_regenerated(api, source, fake_download, db_user):
  job_id = await _run(api, "audio")
  assert fake_download[0] == {"audio_only": True, "audio_quality": "0", "start_time": None, "duration": None,
                              "allow_full_fallback": True}
  assert paths.job_final_path(db_user["id"], job_id).endswith("final.mp3")
  item = api.get(f"/videos/{job_id}").json()
  assert (item["quality"], item["media_type"], item["status"]) == ("audio", "audio", "ready")
  assert item["thumbnail_url"] == "https://img.example/t.jpg"

  played = api.get(api.post(f"/videos/{job_id}/play-url").json()["url"], headers={"Range": "bytes=0-99"})
  assert played.status_code == 206 and played.headers["content-type"] == "audio/mpeg"
  assert ".mp3" in played.headers["content-disposition"]

  token = api.post(f"/videos/{job_id}/share", json={}).json()["token"]
  shared = api.get(f"/shared/{token}").json()
  assert shared["media_type"] == "audio"
  downloaded = api.get(shared["download_url"])
  assert downloaded.headers["content-type"] == "audio/mpeg" and ".mp3" in downloaded.headers["content-disposition"]

  assert api.delete(f"/videos/{job_id}/file").status_code == 200
  again = api.post(f"/videos/{job_id}/regenerate")
  assert again.status_code == 201 and again.json()["requested_quality"] == "audio"


async def test_the_progress_stored_for_tracking_survives_a_status_only_update():
  written = []

  class Reporter:
    def report_soon(self, payload):
      written.append(payload)

  job_store.set_progress_reporter(Reporter())
  try:
    job_store.set_fraction("j1", 0.5)
    job_store.set_fraction("j1", 0.3)
    job_store.update_job("j1", message="Finalisation")
  finally:
    job_store.set_progress_reporter(None)
    job_store.set_fraction("j1", None)
  assert written[-1]["progress"] == 0.5
