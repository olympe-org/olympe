"""A download's picture size: recorded as displayed (rotation applied), given by every answer that
describes the video, and filled in for the earlier ones from their file. Real database and ffmpeg."""
import os
import subprocess
import sys

import pytest

from app import job_store
from app.services import download_pipeline
from app.services import ffmpeg, yt_dlp
from app.storage import paths
from conftest import db_execute
from test_download_ready_and_passage import _video, quiet  # noqa: F401
from test_downloads_lot2 import URL, _launch, source  # noqa: F401

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from backfill_download_dimensions import backfill  # noqa: E402


def _make(path: str, size: str = "640x360", rotation: int | None = None) -> None:
  subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=green:s={size}:d=1:r=10",
                  "-c:v", "libx264", "-pix_fmt", "yuv420p", path], check=True)
  if rotation is not None:                       # only the mark: the pictures are not re-encoded
    marked = path + ".rot.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-display_rotation", str(rotation), "-i", path,
                    "-c", "copy", marked], check=True)
    os.replace(marked, path)


@pytest.mark.parametrize("rotation,expected", [(None, (640, 360)), (90, (360, 640)), (-90, (360, 640)),
                                               (270, (360, 640)), (180, (640, 360))])
async def test_the_size_is_the_displayed_one(tmp_path, rotation, expected):
  path = str(tmp_path / "v.mp4")
  _make(path, rotation=rotation)
  assert await ffmpeg.probe_dimensions(path) == expected


async def test_an_unreadable_file_or_a_sound_has_no_size(tmp_path):
  broken, sound = str(tmp_path / "b.mp4"), str(tmp_path / "a.mp3")
  open(broken, "w").write("rien")
  subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", sound], check=True)
  assert await ffmpeg.probe_dimensions(broken) == (None, None) == await ffmpeg.probe_dimensions(sound)


def _downloads(monkeypatch, **made):
  async def download(job_id, url, folder, audio_only=False, **options):
    path = os.path.join(folder, "a.mp4")
    _make(path, **made)
    if audio_only:
      path = os.path.join(folder, "a.mp3")
      subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", path], check=True)
      os.remove(os.path.join(folder, "a.mp4"))
    return path, False

  monkeypatch.setattr(yt_dlp, "download", download)


async def _finished(api, quality="720p") -> str:
  job_id = _launch(api, quality=quality).json()["job_id"]
  user_id = str((await job_store.db_get_job(job_id))["user_id"])
  assert await download_pipeline.run_download_pipeline(job_id, user_id, URL, None, None, 1, quality) is None
  await db_execute("UPDATE orphee_tasks SET status = 'done', finished_at = now() WHERE related_entity_id = %s", (job_id,))
  return job_id


def _size(item) -> tuple:
  return item["width"], item["height"]


async def test_every_answer_that_describes_the_video_gives_its_size(api, source, monkeypatch, db_user):
  _downloads(monkeypatch, rotation=90)                       # 640x360 shown upright
  job_id = await _finished(api)
  assert _size(api.get(f"/videos/{job_id}").json()) == (360, 640)
  assert _size(api.get("/videos").json()["items"][0]) == (360, 640)
  assert _size(api.get(f"/tracking/download/{job_id}").json()["data"]) == (360, 640)
  (past,) = api.get("/tracking/history").json()["items"]
  assert _size(past["result"]) == (360, 640)
  token = api.post(f"/videos/{job_id}/share", json={}).json()["token"]
  assert _size(api.get(f"/shared/{token}").json()) == (360, 640)

  from app.auth import require_auth
  from app.main import app
  app.dependency_overrides[require_auth] = lambda: {**db_user, "is_admin": True}
  listed = api.get(f"/admin/users/{db_user['id']}/videos")
  assert listed.status_code == 200, listed.text
  assert _size(listed.json()["items"][0]) == (360, 640)
  assert _size(api.get(f"/admin/users/{db_user['id']}/videos/{job_id}").json()) == (360, 640)

  from app.account import export_builder
  assert "width, height" in export_builder._DOWNLOADS
  (row,) = await db_execute(export_builder._DOWNLOADS, (str(db_user["id"]),))
  assert (row["width"], row["height"]) == (360, 640)


async def test_an_mp3_has_no_size(api, source, monkeypatch):
  _downloads(monkeypatch)
  job_id = await _finished(api, "audio")
  item = api.get(f"/videos/{job_id}").json()
  assert _size(item) == (None, None) and item["quality"] == "audio"


# ── The earlier downloads ────────────────────────────────────────────────────

async def _old(user_id, kind="video", **columns) -> str:
  """A download made before: done, no size recorded."""
  values = {"user_id": user_id, "status": "done", "title": "ancien", **columns}
  (row,) = await db_execute(
    f"INSERT INTO orphee_jobs ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id",
    tuple(values.values()))
  job_id = str(row["id"])
  os.makedirs(paths.job_dir(str(user_id), job_id), exist_ok=True)
  if kind == "video":
    _make(paths.job_output_path(str(user_id), job_id, False))
  elif kind == "audio":
    open(paths.job_output_path(str(user_id), job_id, True), "wb").write(b"son")
  elif kind == "broken":
    open(paths.job_output_path(str(user_id), job_id, False), "wb").write(b"rien")
  return job_id


async def _row(job_id):
  job = await job_store.db_get_job(job_id)
  return job["width"], job["height"], job["quality"]


async def test_the_backfill_simulates_then_fills_only_what_is_empty(db_user):
  user = db_user["id"]
  plain = await _old(user)
  kept = await _old(user, quality="720p")                       # a quality already there is not replaced
  audio = await _old(user, kind="audio")
  gone = await _old(user, kind="none")
  broken = await _old(user, kind="broken")
  expired = await _old(user, file_state="expired")
  ids = (plain, kept, audio, gone, broken, expired)
  lines = []
  simulated = await backfill(apply=False, excluded=[], log=lines.append)
  assert simulated["filled"] >= 3 and [await _row(i) for i in ids] == [(None, None, None), (None, None, "720p")] + [(None, None, None)] * 4
  assert not any(expired in line for line in lines)
  await backfill(apply=True, excluded=[], log=lambda line: None)
  assert [await _row(i) for i in ids] == [(640, 360, "360p"), (640, 360, "720p"), (None, None, "audio")] + [(None, None, None)] * 3
  again = []
  assert (await backfill(apply=True, excluded=[], log=again.append))["filled"] == 0


async def test_an_excluded_account_is_not_even_read(db_user):
  job_id = await _old(db_user["id"])
  lines = []
  await backfill(apply=True, excluded=[db_user["username"]], log=lines.append)
  assert await _row(job_id) == (None, None, None) and not any(job_id in line for line in lines)
