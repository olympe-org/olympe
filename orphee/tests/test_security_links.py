"""A link typed by a person must never become an option of a program, nor make the server open an
address of its own. Found on the public preview: `url=--version` was obeyed by yt-dlp."""
import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app import config
from app.main import app
from app.services import download_strategy, yt_dlp
from app.services.safe_links import UnsupportedLink, check_link
from conftest import db_execute

GOOD = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
ATTACKS = [
  # options
  "--version", "-U", "--exec=pre_process:id", "--update-to=a/b@c", "--batch-file=/etc/passwd", "--netrc-cmd=id",
  "--config-locations=/tmp/x", "--plugin-dirs=/tmp", " --version", "--version https://youtube.com/x", "https://--version",
  # private addresses and other protocols
  "http://127.0.0.1:8000/health", "http://localhost/", "http://olympe-hermes:8000/", "http://169.254.169.254/latest/meta-data",
  "http://[::1]/", "http://192.168.1.1/", "http://2130706433/", "file:///etc/passwd", "file:/etc/passwd",
  "ftp://youtube.com/a", "gopher://youtube.com/a", "data:text/plain,x", "ytsearch5:chats", "/etc/passwd",
  # look-alikes and confusions between programs
  "https://youtube.com.pirate.example/x", "https://fauxyoutube.com/x", "https://youtube.co/x", "https://youtube.com@127.0.0.1/x",
  "https://127.0.0.1\\@youtube.com/x", "https://user:pw@youtube.com/x", "https://youtube.com:8000/x", "https://youtube.com:abc/x",
  "https://youtube.com%00.pirate.example/x", "https://уoutube.com/x", "https://youtube.com/\nfile:///etc/passwd",
  "https://youtube.com /x", "https://youtube.com./x", "https://.youtube.com/x", "https://youtube.com/" + "a" * 3000, "", "   ",
]


@pytest.mark.parametrize("attack", ATTACKS)
def test_the_gate_refuses(attack):
  with pytest.raises(UnsupportedLink):
    check_link(attack)


@pytest.mark.parametrize("link", [
  GOOD, "https://youtu.be/jNQXAC9IVRw?t=3", "youtube.com/watch?v=jNQXAC9IVRw", "https://m.youtube.com/shorts/abc",
  "https://www.tiktok.com/@nasa/video/7700397098994273549", "https://vm.tiktok.com/ZMabc/", "http://instagram.com/reel/DNETgEtKHdk/",
  "https://www.twitch.tv/videos/123", "https://clips.twitch.tv/Abc-def_1", "HTTPS://WWW.YOUTUBE.COM/watch?v=a",
])
def test_the_gate_accepts_real_links(link):
  assert check_link(link).lower().endswith(link.lower().removeprefix("https://").removeprefix("http://"))


@pytest.fixture
def launched(monkeypatch):
  """Every program the code would start is recorded instead."""
  commands = []

  async def spawn(*cmd, **kwargs):
    commands.append(list(cmd))
    raise OSError("aucun programme dans ce test")

  monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
  return commands


@pytest.mark.parametrize("attack", ["--version", "http://127.0.0.1:8000/health", "file:///etc/passwd"])
@pytest.mark.parametrize("call", ["download", "get_video_info", "get_source_info"])
async def test_no_program_is_started_for_a_refused_link(launched, tmp_path, call, attack):
  arguments = ("j", attack, str(tmp_path)) if call == "download" else (attack,)
  with pytest.raises(UnsupportedLink):
    await getattr(yt_dlp, call)(*arguments)
  assert launched == []


@pytest.mark.parametrize("call", ["download", "get_video_info", "get_source_info", "search_entries"])
async def test_what_comes_from_a_person_is_after_the_end_of_options(launched, tmp_path, call):
  arguments = {"download": ("j", GOOD, str(tmp_path)), "search_entries": ("--exec=id", 3, 5.0)}.get(call, (GOOD,))
  with pytest.raises(OSError):
    await getattr(yt_dlp, call)(*arguments)
  (cmd,) = launched
  assert cmd[0] == "yt-dlp" and cmd[-2] == "--" and "--ignore-config" in cmd
  assert cmd[-1] == ("ytsearch3:--exec=id" if call == "search_entries" else GOOD)
  assert cmd[cmd.index("--use-extractors") + 1] == yt_dlp._EXTRACTORS and "generic" not in yt_dlp._EXTRACTORS
  assert cmd.count("--") == 1


async def test_the_speed_probe_only_reads_web_addresses(launched):
  for url in ("--output=/tmp/x", "file:///etc/passwd", "-K/etc/passwd"):
    assert await download_strategy.measure_throughput_bps(url, None) is None
  assert launched == []
  assert await download_strategy.measure_throughput_bps("https://cdn.example/v.mp4", None) is None
  (cmd,) = launched
  assert cmd[-2:] == ["--", "https://cdn.example/v.mp4"] and cmd[cmd.index("--proto") + 1] == "=http,https"


class _Hanging:
  returncode, pid, killed = None, 2 ** 22 + 12345, False

  async def communicate(self):
    await asyncio.sleep(60)

  def kill(self):
    type(self).killed, self.returncode = True, -9

  async def wait(self):
    return self.returncode


async def test_a_reading_that_hangs_is_stopped_and_only_a_few_run_at_once(monkeypatch):
  running, most = [0], [0]

  class Counted(_Hanging):
    async def communicate(self):
      running[0] += 1
      most[0] = max(most[0], running[0])
      try:
        await asyncio.sleep(60)
      finally:
        running[0] -= 1

  async def spawn(*cmd, **kwargs):
    return Counted()

  monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
  monkeypatch.setattr(config, "LINK_READ_TIMEOUT_SECONDS", 0.2)
  monkeypatch.setattr(config, "LINK_READ_CONCURRENCY", 2)
  yt_dlp._reading_slots.clear()
  results = await asyncio.gather(*[yt_dlp.get_video_info(GOOD) for _ in range(5)], return_exceptions=True)
  assert all("timed out" in str(r) for r in results) and most[0] == 2 and Counted.killed
  yt_dlp._reading_slots.clear()


# ── Through the routes ───────────────────────────────────────────────────────

@pytest.fixture
async def clean_rate():
  yield
  await db_execute("DELETE FROM orphee_rate_events")


@pytest.mark.parametrize("attack", ["--version", "http://127.0.0.1:8000/health?marque=ssrf"])
def test_the_public_preview_refuses_without_starting_anything(db_user, clean_rate, launched, attack):
  app.dependency_overrides.clear()
  answer = TestClient(app).get("/jobs/preview", params={"url": attack})
  assert answer.status_code == 422 and answer.json()["detail"]["code"] == "SOURCE_UNSUPPORTED" and launched == []


def test_the_other_routes_that_take_a_link_refuse_it_too(api, launched, clean_rate):
  for method, path, body in (("post", "/clipper/probe", {"url": "--version"}),
                             ("post", "/jobs/download", {"url": "--version"}),
                             ("post", "/jobs/download", {"url": "http://127.0.0.1:8000/health"})):
    answer = getattr(api, method)(path, json=body)
    assert answer.status_code == 422 and answer.json()["detail"]["code"] == "SOURCE_UNSUPPORTED", answer.text
  assert launched == []


def test_the_preview_is_limited_per_address_per_minute(db_user, clean_rate, monkeypatch):
  monkeypatch.setattr(config, "PREVIEW_LIMIT_PER_MINUTE", 3)

  async def info(url):
    return {"title": "t", "duration": 1, "thumbnail": None}

  monkeypatch.setattr(yt_dlp, "get_video_info", info)
  app.dependency_overrides.clear()
  client = TestClient(app)
  codes = [client.get("/jobs/preview", params={"url": GOOD}).status_code for _ in range(5)]
  assert codes == [200, 200, 200, 429, 429]
  assert client.get("/jobs/preview", params={"url": GOOD}).json()["detail"]["code"] == "RATE_LIMITED"

  async def elsewhere(scope, receive, send):
    await app({**scope, "client": ("203.0.113.7", 1)}, receive, send)

  assert TestClient(elsewhere).get("/jobs/preview", params={"url": GOOD}).status_code == 200


def test_the_preview_never_takes_every_reading_slot(db_user, clean_rate, monkeypatch):
  from app.routers import video as video_router
  monkeypatch.setattr(video_router, "_previews_running", config.PREVIEW_CONCURRENCY)
  app.dependency_overrides.clear()
  answer = TestClient(app).get("/jobs/preview", params={"url": GOOD})
  assert answer.status_code == 429 and video_router._previews_running == config.PREVIEW_CONCURRENCY


@pytest.mark.parametrize("link,accepted", [
  ("javascript:alert(1)", False), (" JaVaScRiPt:alert(1)", False), ("java\tscript:alert(1)", False),
  ("data:text/html,x", False), ("https://youtube.com/@moi", True), ("@mon-pseudo", True),
])
def test_an_access_request_never_stores_a_link_that_runs_when_clicked(db_user, clean_rate, link, accepted):
  app.dependency_overrides.clear()
  address = f"sec-{uuid.uuid4().hex[:10]}@lot2.test"
  answer = TestClient(app).post("/access-requests", json={"email": address, "link": link})
  assert (answer.status_code == 201) is accepted, answer.text


def test_a_title_cannot_shape_a_response_header(tmp_path):
  from starlette.requests import Request

  from app.file_serving import serve_video
  path = str(tmp_path / "v.mp4")
  open(path, "wb").write(b"0" * 10)
  request = Request({"type": "http", "headers": []})
  response = serve_video(request, path, 'a"; x=\r\nSet-Cookie: y\\.mp4', inline=False, title='a"\r\nb')
  for value in response.headers.values():
    assert "\r" not in value and "\n" not in value
  assert response.headers["content-disposition"].count('"') == 2


def test_a_wrong_password_waits_one_second_and_five_still_pause(db_user, clean_rate):
  import time

  from app import auth
  from app.routers import auth as auth_router
  assert auth._FAIL_DELAY == 1 and auth_router._FAIL_DELAY == 1
  app.dependency_overrides.clear()
  client = TestClient(app)
  durations, codes = [], []
  for _ in range(6):
    started = time.monotonic()
    codes.append(client.post("/auth/login", json={"username": "personne-inconnue-sec", "password": "faux"}).status_code)
    durations.append(time.monotonic() - started)
  assert codes == [401] * 5 + [429]
  assert all(0.95 <= d < 2.0 for d in durations[:5]) and durations[5] < 0.9
