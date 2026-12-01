"""A cancellation that arrives after the work is done changes nothing; and the administrator's list
of what is under way on an account, with the route that cancels each. Real database."""
import os
import uuid

import pytest
from fastapi.testclient import TestClient

from app import auth, clipper_store, job_store, montage_store
from app.auth import create_token
from app.clipper_task_handler import handle_clipper_analysis_cancelled
from app.main import app
from app.montage_task_handler import handle_montage_render_cancelled
from app.storage import paths
from app.video_download_task_handler import handle_video_download_cancelled
from conftest import db_execute

URL = "https://youtu.be/jNQXAC9IVRw"


async def _analysis(user_id) -> str:
  created = await clipper_store.create_source(user_id, URL, URL, "youtube", "Mon analyse", 60, None, None, None, 0, 60)
  return created["source_id"]


async def _render(user_id, status="rendering") -> str:
  (batch,) = await db_execute("INSERT INTO orphee_montage_batches (user_id, title) VALUES (%s, 'Mon montage') RETURNING id", (user_id,))
  (scene,) = await db_execute("INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) "
                              "VALUES (%s, gen_random_uuid(), 1, '{}') RETURNING id", (user_id,))
  (row,) = await db_execute("INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status) "
                            "VALUES (%s, %s, %s, %s) RETURNING id", (user_id, batch["id"], scene["id"], status))
  return str(row["id"])


async def _download(user_id, status="pending") -> str:
  (row,) = await db_execute("INSERT INTO orphee_jobs (user_id, status, title) VALUES (%s, %s, 'Mon fichier') RETURNING id",
                            (user_id, status))
  return str(row["id"])


# ── Too late ────────────────────────────────────────────────────────────────

async def test_an_analysis_already_debited_stays_analyzed_and_the_credit_is_spent_once(db_user):
  user_id = str(db_user["id"])
  await db_execute("UPDATE orphee_users SET clipper_monthly_quota = 2 WHERE id = %s", (user_id,))
  source_id = await _analysis(user_id)
  await clipper_store.update_source(source_id, status=clipper_store.ANALYZING)
  await clipper_store.db_record_success(user_id, source_id, 1.0, 0, 0, 0, 0.0, 1)
  await handle_clipper_analysis_cancelled({"payload": {"source_id": source_id}})
  assert (await clipper_store.db_get_source(source_id))["status"] == "analyzed"
  assert (await clipper_store.db_get_quota_and_remaining(user_id))["remaining"] == 1


@pytest.mark.parametrize("status,expected", [("analyzing", "cancelled"), ("analyzed", "analyzed")])
async def test_an_analysis_not_debited_is_cancelled_unless_it_had_ended(db_user, status, expected):
  source_id = await _analysis(str(db_user["id"]))
  await clipper_store.update_source(source_id, status=status)
  await handle_clipper_analysis_cancelled({"payload": {"source_id": source_id}})
  assert (await clipper_store.db_get_source(source_id))["status"] == expected


@pytest.mark.parametrize("status,kept", [("done", True), ("pending", False)])
async def test_a_finished_download_keeps_its_file(db_user, status, kept):
  user_id = str(db_user["id"])
  job_id = await _download(user_id, status)
  path = paths.job_final_path(user_id, job_id)
  os.makedirs(os.path.dirname(path), exist_ok=True)
  open(path, "wb").write(b"video")
  await handle_video_download_cancelled({"payload": {"job_id": job_id, "user_id": user_id}})
  assert (await job_store.db_get_job(job_id))["status"] == ("done" if kept else "cancelled")
  assert os.path.exists(path) is kept


@pytest.mark.parametrize("status,expected", [("done", "done"), ("rendering", "cancelled")])
async def test_a_finished_render_stays_done(db_user, status, expected):
  render_id = await _render(str(db_user["id"]), status)
  await handle_montage_render_cancelled({"payload": {"render_id": render_id}})
  assert (await montage_store.get_render(render_id))["status"] == expected


# ── GET /admin/users/{user_id}/tasks ────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  app.dependency_overrides.clear()
  return TestClient(app)


@pytest.fixture
async def admin():
  (row,) = await db_execute("INSERT INTO orphee_users (username, password_hash, is_admin) VALUES (%s, 'x', true) RETURNING *",
                            (f"adm-task-{uuid.uuid4().hex[:10]}",))
  yield row
  await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (row["id"],))
  await db_execute("DELETE FROM orphee_users WHERE id = %s", (row["id"],))


def _auth(user) -> dict:
  return {"Authorization": f"Bearer {create_token(str(user['id']), user['username'], user['token_version'])}"}


async def _queued(kind_entity, entity_id, user_id, task_type):
  await db_execute("INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload, related_entity_type, "
                   "related_entity_id) VALUES (%s, 'q-test', %s, '{}', %s, %s)", (task_type, user_id, kind_entity, entity_id))


async def test_the_three_kinds_are_listed_with_their_cancel_route_which_works(client, db_user, admin):
  user_id, head = str(db_user["id"]), _auth(admin)
  ids = {"download": await _download(user_id), "analysis": await _analysis(user_id), "render": await _render(user_id, "queued")}
  await _queued("video_job", ids["download"], user_id, "video_download")
  await _queued("clipper_source", ids["analysis"], user_id, "clipper_analysis")
  await _queued("montage_render", ids["render"], user_id, "montage_render")
  await _download(user_id, "done")
  await _render(user_id, "done")                                      # finished ones are not listed

  answer = client.get(f"/admin/users/{user_id}/tasks", headers=head)
  assert answer.status_code == 200, answer.text
  body = answer.json()
  by_kind = {item["kind"]: item for item in body["items"]}
  assert body["total"] == 3 and {k: v["id"] for k, v in by_kind.items()} == ids
  assert {v["status"] for v in by_kind.values()} == {"queued"}
  assert by_kind["download"]["cancel"] == {"method": "DELETE", "url": f"/admin/users/{user_id}/jobs/{ids['download']}"}
  assert by_kind["analysis"]["cancel"] == {"method": "POST", "url": f"/admin/users/{user_id}/analyses/{ids['analysis']}/cancel"}
  assert by_kind["render"]["cancel"] == {"method": "POST", "url": f"/admin/users/{user_id}/renders/{ids['render']}/cancel"}
  assert by_kind["render"]["title"] == "Mon montage"
  # nothing of the content, no address that opens a file
  for forbidden in (URL, "token=", "thumbnail", "file_url", "data"):
    assert forbidden not in answer.text, forbidden
  assert await db_execute("SELECT 1 FROM orphee_admin_access_log WHERE user_id = %s AND action = 'tasks.list'", (user_id,))

  for item in by_kind.values():
    cancelled = client.request(item["cancel"]["method"], item["cancel"]["url"], headers=head)
    assert cancelled.status_code == 200, (item["kind"], cancelled.text)
  asked = await db_execute("SELECT cancel_requested FROM orphee_tasks WHERE user_id = %s", (user_id,))
  assert len(asked) == 3 and all(row["cancel_requested"] for row in asked)


async def test_only_an_administrator_sees_the_list(client, db_user, admin):
  url = f"/admin/users/{db_user['id']}/tasks"
  assert client.get(url).status_code == 401
  assert client.get(url, headers=_auth(db_user)).status_code == 403                      # even one's own
  assert client.get(url, headers=_auth(admin)).json() == {"total": 0, "items": []}
  for unknown in (str(uuid.uuid4()), "undefined"):
    assert client.get(f"/admin/users/{unknown}/tasks", headers=_auth(admin)).status_code == 404


# ── A malformed identifier is "not found", on every route ───────────────────

async def test_no_route_fails_on_an_identifier_that_is_not_one(api, db_user):
  import re

  from app.auth import require_auth
  app.dependency_overrides[require_auth] = lambda: {**db_user, "is_admin": True}
  tried, failed = 0, []
  everything = {"dry_run": True, "user_id": "undefined", "source_id": "undefined", "render_daily_limit": 1, "value": 1,
                "delta": 1, "reason": "x", "status": "resolved", "message": "m", "title": "t", "version": 1}
  for route in app.routes:
    path = getattr(route, "path", "")
    for method in sorted((getattr(route, "methods", None) or set()) - {"HEAD", "OPTIONS"}):
      if "{" not in path and "/purge/" not in path:
        continue
      url = re.sub(r"\{[a-z_]+\}", "undefined", path)
      for body in ([{}, everything] if method in ("POST", "PUT", "PATCH") else [None]):
        answer = api.request(method, url, json=body)
        tried += 1
        if answer.status_code >= 500 and answer.status_code != 503:
          failed.append((method, path, answer.status_code))
  assert tried > 100 and not failed, failed
  limits = api.put("/admin/storage/users/undefined/limits", json={"render_daily_limit": 1})
  assert limits.status_code == 404 and limits.json()["detail"]["code"] == "USER_NOT_FOUND"


def test_a_database_error_that_is_not_about_the_address_stays_a_server_error(api, monkeypatch):
  """The "not found" answer is only for an identifier the CALLER sent: our own bugs are not hidden."""
  import psycopg

  from app import montage_store

  async def broken(*args, **kwargs):
    raise psycopg.errors.InvalidTextRepresentation('invalid input syntax for type uuid: "valeur-interne"')

  monkeypatch.setattr(montage_store, "get_render", broken)
  client = TestClient(app, raise_server_exceptions=False)
  assert client.get(f"/montage/renders/{uuid.uuid4()}").status_code == 500
