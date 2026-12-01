"""Lot 2: the shared page (owner, publication, and the 410 that answered 500) and the status page."""
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import auth, service_status
from app.main import app
from app.routers import shared, status as status_router
from app.storage import paths
from conftest import db_execute


@pytest.fixture
def anonymous():
  app.dependency_overrides.clear()
  return TestClient(app)


async def _shared_render(user):
  (scene,) = await db_execute("INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) "
                              "VALUES (%s, gen_random_uuid(), 1, '{}') RETURNING id", (user,))
  (batch,) = await db_execute("INSERT INTO orphee_montage_batches (user_id) VALUES (%s) RETURNING id", (user,))
  (render,) = await db_execute(
    "INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status, finished_at, title, description, hashtags, credits) "
    "VALUES (%s, %s, %s, 'done', now(), 'Titre', 'Texte', '{#a}', '[{\"channel\": \"C\", \"url\": \"https://y.example/v\"}]') RETURNING id",
    (user, batch["id"], scene["id"]))
  path = paths.render_final_path(str(render["id"]))
  import os
  os.makedirs(os.path.dirname(path))
  open(path, "wb").write(b"video")
  token = uuid.uuid4().hex + uuid.uuid4().hex[:11]
  await db_execute("INSERT INTO orphee_video_shares (token, video_kind, video_id, user_id, duration) "
                   "VALUES (%s, 'render', %s, %s, 'until_file_expires')", (token, render["id"], user))
  return str(render["id"]), token, path


async def test_the_shared_page_names_the_owner_and_gives_the_publication_and_nothing_else(anonymous, db_user):
  _, token, _ = await _shared_render(str(db_user["id"]))
  body = anonymous.get(f"/shared/{token}").json()
  assert body["owner_username"] == db_user["username"] and body["is_owner"] is False
  assert set(body["publication"]) == {"title", "description", "hashtags", "description_with_hashtags"}
  assert body["publication"]["title"] == "Titre" and "#a" in body["publication"]["description_with_hashtags"]
  text = anonymous.get(f"/shared/{token}").text
  assert db_user["email"] not in text and str(db_user["id"]) not in text


async def test_only_the_owners_valid_session_sets_is_owner(anonymous, db_user):
  _, token, _ = await _shared_render(str(db_user["id"]))
  mine = auth.create_token(str(db_user["id"]), db_user["username"], 0)
  stale = auth.create_token(str(db_user["id"]), db_user["username"], 7)
  closed = auth.create_token(str(db_user["id"]), db_user["username"], 0, str(uuid.uuid4()))
  for header, expected in ((f"Bearer {mine}", True), (f"Bearer {stale}", False), (f"Bearer {closed}", False),
                           ("Bearer rubbish", False), ("Basic xx", False)):
    answer = anonymous.get(f"/shared/{token}", headers={"Authorization": header})
    assert answer.status_code == 200 and answer.json()["is_owner"] is expected


def test_an_address_used_as_identifier_is_never_shown():
  assert shared.public_username("jane@mail.com") is None
  assert shared.public_username("@machaine") == "@machaine"


async def test_a_shared_video_whose_file_is_gone_answers_410_and_not_500(anonymous, db_user):
  import os
  _, token, path = await _shared_render(str(db_user["id"]))
  os.remove(path)
  answer = anonymous.get(f"/shared/{token}")
  assert answer.status_code == 410
  detail = answer.json()["detail"]
  assert (detail["code"], detail["status"], detail["title"]) == ("SHARE_VIDEO_UNAVAILABLE", "expired", "Titre")


# ── Status ───────────────────────────────────────────────────────────────────

def test_a_kind_of_task_is_judged_from_free_signals():
  state = service_status.task_state
  assert state(False, 0, 0, None) == "down"
  assert state(True, 3, 3, None) == "degraded" and state(True, 2, 2, None) == "operational"
  assert state(True, 3, 4, None) == "operational" and state(True, 0, 0, 901) == "degraded"


def test_a_day_without_a_check_is_unknown_not_available():
  rows = [{"day": date(2026, 11, 28), "total": 4, "down": 1, "degraded": 0}]
  days = service_status.day_summaries(rows, date(2026, 11, 28), 3)
  assert days[0] == {"date": "2026-11-26", "state": "unknown", "availability": None}
  assert days[-1] == {"date": "2026-11-28", "state": "down", "availability": 75.0}


@pytest.fixture
async def clean_status(monkeypatch):
  status_router.clear_cache()
  yield
  status_router.clear_cache()
  try:
    for table in ("orphee_service_heartbeats", "orphee_status_samples", "orphee_incidents"):
      await db_execute(f"DELETE FROM {table}")
  except Exception:
    pass


async def test_the_status_page_is_public_follows_the_workers_and_leaks_nothing(anonymous, db_user, clean_status):
  states = await service_status.sample_once()
  assert states["render"] == "down" and states["api"] == "operational"          # no worker has spoken
  await service_status.heartbeat(["clipper", "video"])
  states = await service_status.sample_once()
  assert states["render"] == states["analysis"] == states["download"] == states["queue"] == "operational"
  await db_execute("INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload, status, error, error_kind, started_at, finished_at) "
                   "SELECT 'video_download', 'video', %s, '{}', 'failed', 'SECRET host pi-4 refused', 'transient', now(), now() "
                   "FROM generate_series(1, 3)", (str(db_user["id"]),))
  assert (await service_status.sample_once())["download"] == "degraded"
  answer = anonymous.get("/status")
  assert answer.status_code == 200
  body = answer.json()
  assert {s["id"] for s in body["services"]} == {"api", "queue", "analysis", "render", "download", "storage"}
  render = next(s for s in body["services"] if s["id"] == "render")
  assert render["state"] == "operational" and len(render["days"]) == 30 and render["availability_30d"] == pytest.approx(66.67)
  assert next(d for d in body["task_durations"] if d["id"] == "render") == {"id": "render", "name": "Montage", "average_seconds": None, "sample_size": 0}
  for secret in ("SECRET", "pi-4", str(db_user["id"]), db_user["username"], "worker:"):
    assert secret not in answer.text
  assert anonymous.get("/status").json()["generated_at"] == body["generated_at"]        # cached


async def test_incidents_are_for_admins_and_show_current_then_past(anonymous, db_user, clean_status):
  headers = {"Authorization": f"Bearer {auth.create_token(str(db_user['id']), db_user['username'], 0)}"}
  body = {"title": "Rendus lents", "components": ["render"], "message": "Nous regardons."}
  assert anonymous.post("/admin/incidents", json=body, headers=headers).status_code == 403
  await db_execute("UPDATE orphee_users SET is_admin = true WHERE id = %s", (str(db_user["id"]),))
  created = anonymous.post("/admin/incidents", json=body, headers=headers)
  assert created.status_code == 201
  incident = created.json()["id"]
  assert [i["id"] for i in anonymous.get("/status").json()["incidents"]["current"]] == [incident]
  update = {"status": "resolved", "message": "Corrigé."}
  closed = anonymous.post(f"/admin/incidents/{incident}/updates", json=update, headers=headers).json()
  assert closed["resolved_at"] and [u["status"] for u in closed["updates"]] == ["investigating", "resolved"]
  assert anonymous.post(f"/admin/incidents/{incident}/updates", json=update, headers=headers).json()["detail"]["code"] == "INCIDENT_CLOSED"
  lists = anonymous.get("/status").json()["incidents"]
  assert lists["current"] == [] and [i["id"] for i in lists["past"]] == [incident]


def test_the_credit_costs_are_public(anonymous):
  body = anonymous.get("/clipper/costs?clips=2").json()
  assert body["unit"] == "credits" and "analysis" in body["actions"] and body["render_quote"]["clips"] == 2
