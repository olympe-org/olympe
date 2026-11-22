""""My tasks": GET /tracking/active and the single stream GET /tracking/stream, on a real PostgreSQL
database (see conftest.db_user). The same envelope as /tracking/{kind}/{id}, plus title, project_id and a link to the result."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import task_queue
from app.auth import require_auth
from app.main import app
from app.routers import tracking
from app.task_events import bus

from conftest import db_execute

pytestmark = pytest.mark.asyncio

ENVELOPE_KEYS = {"kind", "id", "status", "phase", "progress", "message", "error", "updated_at", "data"}


@pytest.fixture
def api(api, monkeypatch):
  """The shared signed-in client, with the queue reporting no task (so no queue position is looked up)."""
  async def no_task(*args, **kwargs):
    return None
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", no_task)
  return api


def _ago(hours):
  return datetime.now(timezone.utc) - timedelta(hours=hours)


async def _project(user):
  return str((await db_execute("INSERT INTO orphee_projects (user_id, type) VALUES (%s, 'clips_ai') RETURNING id", (user["id"],)))[0]["id"])


async def _job(user, status="downloading", title="Un téléchargement", finished_hours_ago=None, project_id=None, error=None):
  return str((await db_execute(
    "INSERT INTO orphee_jobs (user_id, title, status, project_id, finished_at, error) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
    (user["id"], title, status, project_id, _ago(finished_hours_ago) if finished_hours_ago is not None else None, error)))[0]["id"])


async def _analysis(user, status="analyzing", title="Un stream", project_id=None, finished_hours_ago=None):
  row = (await db_execute(
    "INSERT INTO orphee_clipper_sources (user_id, url, source_webpage_url, platform, status, title, project_id, steps) "
    "VALUES (%s, 'https://youtu.be/x', 'https://youtu.be/x', 'youtube', %s, %s, %s, %s) RETURNING id",
    (user["id"], status, title, project_id, Jsonb({}))))[0]
  if finished_hours_ago is not None:     # the trigger sets finished_at on a status change: we move it back by hand
    await db_execute("UPDATE orphee_clipper_sources SET finished_at = %s WHERE id = %s", (_ago(finished_hours_ago), row["id"]))
  return str(row["id"])


async def _render(user, status="rendering", title=None, batch_title="Lot", project_id=None, finished_hours_ago=None):
  batch = (await db_execute("INSERT INTO orphee_montage_batches (user_id, title) VALUES (%s, %s) RETURNING id", (user["id"], batch_title)))[0]["id"]
  scene = (await db_execute("INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) VALUES (%s, gen_random_uuid(), 1, '{}') RETURNING id",
                            (user["id"],)))[0]["id"]
  return str((await db_execute(
    "INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status, title, project_id, progress, finished_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, 0.25, %s) RETURNING id",
    (user["id"], batch, scene, status, title, project_id, _ago(finished_hours_ago) if finished_hours_ago is not None else None)))[0]["id"])


def _by_id(body):
  return {item["id"]: item for item in body["items"]}


# ── GET /tracking/active ─────────────────────────────────────────────────────

async def test_active_lists_running_and_recent_tasks_of_every_category_with_the_usual_envelope(api, db_user):
  project = await _project(db_user)
  running_download = await _job(db_user, project_id=project)
  analysis = await _analysis(db_user, project_id=project)
  render = await _render(db_user, "rendering", title=None, batch_title="Mon lot", project_id=project)
  done_render = await _render(db_user, "done", title="Clip fini", finished_hours_ago=2)
  done_job = await _job(db_user, "done", title="DL fini", finished_hours_ago=3)
  body = api.get("/tracking/active").json()
  items = _by_id(body)
  assert set(items) == {running_download, analysis, render, done_render, done_job} and body["recent_hours"] == 24
  assert all(ENVELOPE_KEYS <= set(item) and {"title", "project_id", "result_url"} <= set(item) for item in items.values())
  assert (items[running_download]["kind"], items[running_download]["status"], items[running_download]["phase"]) == ("download", "running", "downloading")
  assert (items[analysis]["kind"], items[analysis]["status"], items[analysis]["title"]) == ("analysis", "running", "Un stream")
  assert (items[render]["kind"], items[render]["status"], items[render]["progress"], items[render]["title"]) == ("render", "running", 0.25, "Mon lot")
  assert items[running_download]["project_id"] == project and items[done_job]["project_id"] is None
  assert {i["status"] for i in body["items"][:3]} == {"running"}                                            # active ones first
  assert json.dumps(body)                                                                                    # serializable as is


async def test_finished_tasks_older_than_24_hours_and_other_accounts_are_left_out(api, db_user):
  await _job(db_user, "done", finished_hours_ago=30)
  await _render(db_user, "done", title="Vieux", finished_hours_ago=48)
  await _analysis(db_user, "analyzed", finished_hours_ago=25)
  recent = await _job(db_user, "failed", title="Raté", finished_hours_ago=1, error="Vidéo indisponible")
  other = (await db_execute("INSERT INTO orphee_users (username, password_hash) VALUES (%s, 'x') RETURNING *", (f"o-{uuid.uuid4().hex[:8]}",)))[0]
  try:
    await _job(other)
    items = _by_id(api.get("/tracking/active").json())
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (other["id"],))
  assert set(items) == {recent} and items[recent]["status"] == "failed"
  assert items[recent]["error"] == {"code": "DOWNLOAD_FAILED", "message": "Vidéo indisponible"}


async def test_the_result_link_points_to_my_videos_or_to_the_selection_step_of_the_project(api, db_user):
  project = await _project(db_user)
  job = await _job(db_user, "done", finished_hours_ago=1)
  render = await _render(db_user, "done", title="Clip", finished_hours_ago=1, project_id=project)
  analysis = await _analysis(db_user, "analyzed", project_id=project, finished_hours_ago=1)
  orphan_analysis = await _analysis(db_user, "analyzed", finished_hours_ago=1)
  running = await _job(db_user)
  items = _by_id(api.get("/tracking/active").json())
  assert items[job]["result_url"] == f"https://vexia.studio/videos/{job}"
  assert items[render]["result_url"] == f"https://vexia.studio/videos/{render}"
  assert items[analysis]["result_url"] == f"https://vexia.studio/studio/{project}?step=selection"
  assert items[orphan_analysis]["result_url"] is None            # no project: the front has no page for this result
  assert items[running]["result_url"] is None                    # no result until it is finished


async def test_a_source_being_prepared_again_is_listed_as_a_task(api, db_user):
  source = await _analysis(db_user, "analyzed")
  await db_execute("UPDATE orphee_clipper_sources SET purged_at = now(), restore_requested_at = now() WHERE id = %s", (source,))
  restoring = [i for i in api.get("/tracking/active").json()["items"] if i["kind"] == "source_files"]
  assert [(i["id"], i["status"], i["phase"]) for i in restoring] == [(source, "running", "preparing")]


async def test_opening_an_old_analysis_does_not_make_it_a_recent_task(api, db_user):
  """`updated_at` moves on every read (file retention): only the analysis' end counts."""
  old = await _analysis(db_user, "analyzed", finished_hours_ago=72)
  await db_execute("UPDATE orphee_clipper_sources SET last_accessed_at = now() WHERE id = %s", (old,))
  assert old not in _by_id(api.get("/tracking/active").json())


async def test_the_list_is_capped(api, db_user, monkeypatch):
  from app import config
  monkeypatch.setattr(config, "TRACKING_ACTIVE_MAX_ITEMS", 2)
  for _ in range(4):
    await _job(db_user)
  assert len(api.get("/tracking/active").json()["items"]) == 2


async def test_the_task_envelope_never_carries_cost_or_tokens_for_a_user(api, db_user):
  await _analysis(db_user, "analyzed", finished_hours_ago=1)
  await _render(db_user, "done", title="Clip", finished_hours_ago=1)
  dumped = json.dumps(api.get("/tracking/active").json()).lower()
  assert "cost_estimate" not in dumped and "gemini_tokens" not in dumped and "verify_cost" not in dumped


async def test_a_task_finishing_stamps_the_analysis_end_date_and_a_retry_clears_it(db_user):
  source = await _analysis(db_user, "analyzing")
  assert (await db_execute("SELECT finished_at FROM orphee_clipper_sources WHERE id = %s", (source,)))[0]["finished_at"] is None
  await db_execute("UPDATE orphee_clipper_sources SET status = 'analyzed' WHERE id = %s", (source,))
  assert (await db_execute("SELECT finished_at FROM orphee_clipper_sources WHERE id = %s", (source,)))[0]["finished_at"] is not None
  await db_execute("UPDATE orphee_clipper_sources SET last_accessed_at = now() WHERE id = %s", (source,))       # a read does not move it
  stamped = (await db_execute("SELECT finished_at FROM orphee_clipper_sources WHERE id = %s", (source,)))[0]["finished_at"]
  await db_execute("UPDATE orphee_clipper_sources SET status = 'analyzing' WHERE id = %s", (source,))
  assert (await db_execute("SELECT finished_at FROM orphee_clipper_sources WHERE id = %s", (source,)))[0]["finished_at"] is None
  assert stamped is not None


# ── GET /tracking/stream ─────────────────────────────────────────────────────

class _Ticks:
  """Replaces the bus wait: on each "tick", runs the next action (a database write)."""

  def __init__(self, monkeypatch, actions):
    self.actions = list(actions)
    monkeypatch.setattr(bus, "wait_for_change", self)

  async def __call__(self):
    if not self.actions:
      raise StopAsyncIteration
    await self.actions.pop(0)()


async def _collect(user, until=None, limit=20):
  """The frames the stream emitted, until the simulated actions run out."""
  frames = []
  stream = tracking._feed_events(user)
  try:
    async for frame in stream:
      frames.append(frame)
      if len(frames) >= limit:
        break
  except (StopAsyncIteration, RuntimeError):
    pass
  return frames


def _events(frames):
  return [json.loads(f[len("data: "):]) for f in frames if f.startswith("data: ")]


async def test_the_stream_sends_my_active_tasks_then_each_creation_progress_and_end(db_user, monkeypatch):
  running = await _render(db_user, "rendering", title="Clip")
  new_job = {}

  async def progress():
    await db_execute("UPDATE orphee_montage_renders SET progress = 0.8 WHERE id = %s", (running,))

  async def create():
    new_job["id"] = await _job(db_user, "downloading", title="Nouveau")

  async def finish():
    await db_execute("UPDATE orphee_montage_renders SET status = 'done', progress = 1, finished_at = now() WHERE id = %s", (running,))

  async def idle():
    return None
  _Ticks(monkeypatch, [progress, create, finish, idle])
  frames = await _collect(db_user)
  assert frames[0] == ": connected\n\n"
  events = _events(frames)
  render_events = [e for e in events if e["id"] == running]
  assert [e["progress"] for e in render_events][:2] == [0.25, 0.8]                              # connexion, puis progression
  assert render_events[-1]["status"] == "done" and render_events[-1]["result_url"].endswith(f"/videos/{running}")   # fin + lien
  assert any(e["id"] == new_job["id"] and e["kind"] == "download" and e["title"] == "Nouveau" for e in events)      # creation
  assert all(ENVELOPE_KEYS <= set(e) for e in events)
  sent = [(e["id"], e["status"], e["progress"]) for e in events]
  assert len(sent) == len(set(sent))                                                              # never the same state twice


async def test_a_task_created_and_finished_between_two_ticks_is_not_missed(db_user, monkeypatch):
  created = {}

  async def blink():
    created["id"] = await _job(db_user, "done", title="Éclair", finished_hours_ago=0)

  async def idle():
    return None
  _Ticks(monkeypatch, [blink, idle])
  events = _events(await _collect(db_user))
  assert [(e["id"], e["status"]) for e in events] == [(created["id"], "done")]


async def test_old_finished_tasks_are_not_replayed_on_connection_and_an_idle_stream_keeps_alive(db_user, monkeypatch):
  await _job(db_user, "done", finished_hours_ago=2)                 # visible in /tracking/active, not replayed here
  monkeypatch.setattr(tracking, "FEED_KEEPALIVE_SECONDS", 0.0)

  async def idle():
    return None
  _Ticks(monkeypatch, [idle])
  frames = await _collect(db_user)
  assert _events(frames) == [] and ": keepalive\n\n" in frames


async def test_the_stream_is_a_fetch_endpoint_with_an_authorization_header(db_user, monkeypatch):
  async def finite(user):
    yield ": connected\n\n"
    yield 'data: {"kind": "render"}\n\n'
  monkeypatch.setattr(tracking, "_feed_events", finite)
  app.dependency_overrides.clear()
  anonymous = TestClient(app)
  from app import auth
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  assert anonymous.get("/tracking/stream").status_code == 401                                      # no token in the URL: the header is required
  assert anonymous.get("/tracking/stream?token=abc").status_code == 401
  app.dependency_overrides[require_auth] = lambda: db_user
  try:
    response = TestClient(app).get("/tracking/stream")
  finally:
    app.dependency_overrides.clear()
  assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
  assert response.headers["cache-control"] == "no-cache" and response.headers["x-accel-buffering"] == "no"
  assert response.text == ': connected\n\ndata: {"kind": "render"}\n\n'
