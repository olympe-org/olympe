"""Lot 2, "En cours": history of ended tasks, the task before a waiting one, a queued render's picture."""
import uuid
from datetime import datetime, timezone

from app import task_queue, tracking_history
from conftest import db_execute


async def _render(user_id, status="queued", timeline_source='{"type": "url", "url": "https://youtu.be/a", "start": 0, "end": 5}',
                  project_id=None, title=None, **columns):
  (scene,) = await db_execute(
    "INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) VALUES (%s, gen_random_uuid(), 1, %s) RETURNING id",
    (user_id, f'{{"timeline": [{{"source": {timeline_source}}}]}}'))
  (batch,) = await db_execute("INSERT INTO orphee_montage_batches (user_id, title) VALUES (%s, %s) RETURNING id", (user_id, title))
  values = {"user_id": user_id, "batch_id": batch["id"], "scene_id": scene["id"], "status": status, "project_id": project_id, **columns}
  (row,) = await db_execute(
    f"INSERT INTO orphee_montage_renders ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id",
    tuple(values.values()))
  return str(row["id"])


def test_periods_start_at_midnight_and_monday_in_paris_within_seven_days():
  now = datetime(2026, 11, 26, 23, 30, tzinfo=timezone.utc)                  # Friday 00:30 in Paris
  assert tracking_history.period_start("today", now) == datetime(2026, 11, 26, 23, 0, tzinfo=timezone.utc)
  assert tracking_history.period_start("week", now) == datetime(2026, 11, 22, 23, 0, tzinfo=timezone.utc)
  assert (now - tracking_history.period_start("all", now)).days == 7
  assert tracking_history.shape_of(1080, 1920) == "9:16" and tracking_history.shape_of(None, 1920) is None


async def test_history_lists_ended_tasks_of_seven_days_with_the_expected_shape(api, db_user):
  user = str(db_user["id"])
  await db_execute(
    "INSERT INTO orphee_jobs (user_id, title, status, finished_at, quality, duration_seconds, thumbnail_url) VALUES "
    "(%s, 'dl', 'done', now(), '720p', 42, 'https://img.example/a.jpg'), (%s, 'vieux', 'done', now() - interval '8 days', NULL, 1, NULL), "
    "(%s, 'annulé', 'cancelled', now(), NULL, NULL, NULL)", (user, user, user))
  await db_execute(
    "INSERT INTO orphee_clipper_sources (user_id, url, platform, status, title, requested_start_seconds, requested_end_seconds, finished_at) "
    "VALUES (%s, 'u', 'youtube', 'failed', 'analyse ratée', 0, 60, now() - interval '1 minute')", (user,))
  done = await _render(user, "done", finished_at=datetime.now(timezone.utc), width=1080, height=1920, duration_seconds=12.5, title="montage")
  await _render(user, "queued")
  body = api.get("/tracking/history").json()
  assert body["total"] == 3 and [i["kind"] for i in body["items"]].count("render") == 1
  by_kind = {i["kind"]: i for i in body["items"]}
  assert by_kind["download"]["result"] == {"files": 1, "quality": "720p", "video_seconds": 42.0, "width": None, "height": None}
  assert by_kind["render"]["result"] == {"montage_seconds": 12.5, "shape": "9:16"} and by_kind["render"]["video_id"] == done
  assert by_kind["render"]["credits_refunded"] is None and by_kind["render"]["processing_seconds"] is None
  failed = by_kind["analysis"]
  assert (failed["status"], failed["result"], failed["credits_refunded"], failed["video_id"]) == ("failed", None, True, None)
  assert api.get("/tracking/history?limit=1&offset=1").json()["items"][0]["id"] == body["items"][1]["id"]
  assert api.get("/tracking/history?period=month").status_code == 422


async def test_the_task_before_is_named_only_when_it_is_mine(db_user):
  user, other = str(db_user["id"]), str(uuid.uuid4())
  await db_execute("INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')", (other, f"o-{other[:8]}"))
  queue = f"q-{uuid.uuid4().hex[:8]}"
  try:
    tasks = []
    for owner, name in ((user, "la mienne"), (other, "SECRET d'un autre"), (user, "celle qui attend")):
      render = await _render(owner, title=name)
      tasks.append(await task_queue.enqueue_task("montage_render", queue, owner, {}, "montage_render", render))
    assert await tracking_history.previous_title(tasks[2]) == "la mienne"     # never the other account's
    assert await tracking_history.previous_title(tasks[0]) is None
    assert await tracking_history.previous_title(tasks[1]) is None
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (other,))


async def test_a_queued_render_shows_the_picture_of_its_first_source(api, db_user):
  user = str(db_user["id"])
  (project,) = await db_execute("INSERT INTO orphee_projects (user_id, type, step) VALUES (%s, 'montage', 'source') RETURNING id", (user,))
  render = await _render(user)
  assert api.get(f"/tracking/render/{render}").json()["data"]["thumbnail_url"] is None        # nothing recorded
  await db_execute(
    "INSERT INTO orphee_project_sources (project_id, url, platform, thumbnail_url, position) VALUES (%s, 'https://youtu.be/a', 'youtube', 'https://img.example/s.jpg', 0)",
    (project["id"],))
  assert api.get(f"/tracking/render/{render}").json()["data"]["thumbnail_url"] == "https://img.example/s.jpg"
