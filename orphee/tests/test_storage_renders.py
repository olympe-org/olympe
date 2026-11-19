"""« Mes vidéos » après rétention : statut du fichier, 410 + Régénérer, accès
enregistré, miniatures conservées. Store en mémoire, file simulée."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import admin_settings, clipper_store, task_queue
from app.auth import require_auth
from app.main import app
from app.montage.limits import SceneLimits
from app.services import budget
from app.services.email import create_download_token

import montage_store_fake
from montage_fixtures import clip, scene

USER = {"id": "u1", "is_admin": False, "username": "u"}
OTHER = {"id": "u2", "is_admin": False, "username": "o"}


def _async(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture
def env(monkeypatch):
  store = montage_store_fake.install(monkeypatch)
  state = {"user": USER, "enqueued": []}

  async def enqueue(**kw):
    state["enqueued"].append(kw)
    return "task-1"

  async def moment(moment_id):
    return {"id": moment_id, "user_id": "u1", "source_id": "s1", "platform": "youtube", "channel_id": "UC1",
            "channel_name": "C", "audio_language_used": "fr", "url": "https://youtu.be/x", "publish_title": "T"}

  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr("app.routers.montage_renders.load_limits", _async(SceneLimits()))
  monkeypatch.setattr(task_queue, "enqueue_task", enqueue)
  monkeypatch.setattr(clipper_store, "db_get_moment_for_montage", moment)
  monkeypatch.setattr(budget, "assert_ai_spend_allowed", _async(None))
  app.dependency_overrides[require_auth] = lambda: state["user"]
  yield store, state, TestClient(app)
  app.dependency_overrides.clear()


async def _done_render(store, storage_base, file_state="available", with_file=True, finished_days_ago=1):
  payload = scene(clips=[clip(10, 20, source_type="moment")])
  batch = await store.create_batch("u1", "s1", "Lot")
  scene_row = await store.create_scene("u1", payload)
  render = await store.create_render("u1", batch["id"], scene_row["id"], "11111111-1111-1111-1111-111111111111", "fr")
  rid = render["id"]
  directory = storage_base / "renders" / rid
  directory.mkdir(parents=True)
  (directory / "thumbnail.jpg").write_bytes(b"jpg")
  fields = dict(status="done", title="Ma vidéo", finished_at=datetime.now(timezone.utc) - timedelta(days=finished_days_ago),
                thumbnail_path=str(directory / "thumbnail.jpg"), file_state=file_state)
  if with_file:
    (directory / "final.mp4").write_bytes(b"0123456789")
    fields["output_path"] = str(directory / "final.mp4")
  store.renders[rid].update(fields)
  return rid


@pytest.mark.asyncio
async def test_available_video_shows_its_expiry_date(env, storage_base):
  store, _, client = env
  rid = await _done_render(store, storage_base, finished_days_ago=1)
  item = client.get("/montage/videos").json()["items"][0]
  assert item["file_status"] == "available" and item["file_available"] and not item["can_regenerate"]
  assert item["file_url"] == f"/montage/videos/{rid}/file" and item["file_status_label"] is None
  days = (datetime.fromisoformat(item["expires_at"]) - datetime.fromisoformat(item["finished_at"])).days
  assert days == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("state,label", [("expired", "expirée"), ("evicted", "retirée du serveur"), ("deleted", "supprimée")])
async def test_unavailable_video_stays_in_the_history_with_its_status(env, storage_base, state, label):
  store, _, client = env
  rid = await _done_render(store, storage_base, file_state=state, with_file=False)
  item = client.get("/montage/videos").json()["items"][0]
  assert (item["file_status"], item["file_status_label"], item["file_available"], item["can_regenerate"]) == (state, label, False, True)
  assert item["file_url"] is None and item["expires_at"] is None
  assert item["thumbnail_url"] == f"/montage/videos/{rid}/thumbnail"       # la miniature survit
  assert client.get(f"/montage/videos/{rid}/thumbnail?token={create_download_token(rid)}").status_code == 200
  detail = client.get(f"/montage/videos/{rid}")
  assert detail.status_code == 200 and detail.json()["can_regenerate"]


@pytest.mark.asyncio
async def test_file_of_an_expired_video_answers_410_with_the_regenerate_action(env, storage_base):
  store, _, client = env
  rid = await _done_render(store, storage_base, file_state="expired", with_file=False)
  response = client.get(f"/montage/videos/{rid}/file?token={create_download_token(rid)}")
  detail = response.json()["detail"]
  assert response.status_code == 410 and detail["code"] == "VIDEO_FILE_EXPIRED" and f"/videos/{rid}/regenerate" in detail["action"]


@pytest.mark.asyncio
async def test_downloading_counts_as_an_access_and_serves_accents_safely(env, storage_base, touched):
  store, _, client = env
  rid = await _done_render(store, storage_base)
  response = client.get(f"/montage/videos/{rid}/file?token={create_download_token(rid)}", headers={"Range": "bytes=0-3"})
  assert response.status_code == 206 and response.content == b"0123"
  assert touched["renders"] == [rid]
  assert "vid" in response.headers["content-disposition"] and "é" not in response.headers["content-disposition"]


@pytest.mark.asyncio
async def test_regenerate_relaunches_from_the_saved_scene_and_links_the_old_render(env, storage_base):
  store, state, client = env
  rid = await _done_render(store, storage_base, file_state="expired", with_file=False)
  response = client.post(f"/montage/videos/{rid}/regenerate")
  body = response.json()
  assert response.status_code == 201 and body["status"] == "queued" and body["previous_render_id"] == rid
  assert body["scene_id"] == store.renders[rid]["scene_id"]               # même scène, pas de nouvelle version
  assert state["enqueued"][0]["payload"] == {"render_id": body["id"]}
  assert store.renders[rid]["file_state"] == "expired"                    # l'ancienne ligne reste dans l'historique


@pytest.mark.asyncio
async def test_regenerate_refuses_a_video_still_on_the_server(env, storage_base):
  store, state, client = env
  rid = await _done_render(store, storage_base)
  assert client.post(f"/montage/videos/{rid}/regenerate").status_code == 409 and state["enqueued"] == []


@pytest.mark.asyncio
async def test_regenerate_of_another_account_is_a_404(env, storage_base):
  store, state, client = env
  rid = await _done_render(store, storage_base, file_state="evicted", with_file=False)
  state["user"] = OTHER
  assert client.post(f"/montage/videos/{rid}/regenerate").status_code == 404 and state["enqueued"] == []


# ── Limite quotidienne via l'API, « Mon espace », suppression d'un fichier ──

def _limit(monkeypatch, limit, used):
  from app.storage import quota
  async def effective(key, fallback, as_of=None):
    return limit if key == "render_daily_limit" else fallback
  monkeypatch.setattr(admin_settings, "get_effective", effective)
  monkeypatch.setattr(quota, "renders_today", _async(used))


def _moment_scene():
  return scene(clips=[clip(10, 20, source_type="moment")])


def test_a_render_over_the_daily_limit_answers_429_with_the_reset_time_and_creates_nothing(env, monkeypatch):
  store, state, client = env
  _limit(monkeypatch, 3, 3)
  response = client.post("/montage/renders", json={"scene": _moment_scene()})
  detail = response.json()["detail"]
  assert response.status_code == 429 and detail["code"] == "RENDER_LIMIT_REACHED"
  assert "resets_at" in detail and detail["limit"] == 3
  assert state["enqueued"] == [] and store.renders == {}


def test_a_batch_over_the_limit_is_refused_as_a_whole(env, monkeypatch):
  store, state, client = env
  _limit(monkeypatch, 5, 3)
  items = [{"moment_id": "11111111-1111-1111-1111-111111111111", "scene": _moment_scene()} for _ in range(3)]
  response = client.post("/montage/batches", json={"source_id": "s1", "items": items})
  assert response.status_code == 429 and state["enqueued"] == [] and store.renders == {}   # ni un seul des 3 lancé


def test_a_batch_within_the_limit_runs(env, monkeypatch):
  store, state, client = env
  _limit(monkeypatch, 5, 3)
  items = [{"moment_id": "11111111-1111-1111-1111-111111111111", "scene": _moment_scene()} for _ in range(2)]
  assert client.post("/montage/batches", json={"source_id": "s1", "items": items}).status_code == 201
  assert len(state["enqueued"]) == 2


def test_regenerating_also_counts_against_the_limit(env, monkeypatch, storage_base):
  import asyncio
  store, state, client = env
  rid = asyncio.run(_done_render(store, storage_base, file_state="expired", with_file=False))
  _limit(monkeypatch, 1, 1)
  assert client.post(f"/montage/videos/{rid}/regenerate").status_code == 429


@pytest.fixture
def my_storage(monkeypatch):
  from app.storage import quota
  rows = []
  monkeypatch.setattr(quota, "used_bytes", _async(150 * 1024 * 1024))
  monkeypatch.setattr(quota, "renders_today", _async(2))
  monkeypatch.setattr(quota, "list_user_videos", _async(rows))
  return rows


def test_my_storage_shows_my_space_my_quota_and_my_videos(env, my_storage):
  store, state, client = env
  now = datetime.now(timezone.utc)
  my_storage.append({"id": "r1", "title": "Clip", "file_size_bytes": 100 * 1024 * 1024, "file_state": "available",
                     "finished_at": now - timedelta(days=2), "file_deleted_at": None})
  my_storage.append({"id": "r2", "title": "Ancien", "file_size_bytes": 50 * 1024 * 1024, "file_state": "evicted",
                     "finished_at": now - timedelta(days=40), "file_deleted_at": now})
  body = client.get("/montage/storage").json()
  assert body["used_bytes"] == 150 * 1024 * 1024 and body["quota_bytes"] == 2 * 1024 ** 3 and not body["quota_exceeded"]
  assert body["retention_days"] == 30 and body["renders_today"] == 2 and body["daily_render_limit"] is None
  first, second = body["videos"]
  assert (first["file_status"], first["can_regenerate"]) == ("available", False) and first["expires_at"]
  assert (second["file_status"], second["file_status_label"], second["can_regenerate"]) == ("evicted", "retirée du serveur", True)
  assert second["expires_at"] is None
  assert "cost" not in str(body).lower() and "token" not in str(body).lower()


@pytest.mark.asyncio
async def test_delete_video_file_keeps_the_history_and_frees_the_space(env, storage_base, monkeypatch):
  from app.storage import retention
  store, _, client = env
  rid = await _done_render(store, storage_base)
  marked = []
  monkeypatch.setattr(retention, "mark_render_file_deleted", lambda r, state, reason: marked.append((r, state, reason)) or _async(None)())
  response = client.delete(f"/montage/videos/{rid}/file")
  assert response.status_code == 200 and response.json()["freed_bytes"] == 10
  assert not (storage_base / "renders" / rid / "final.mp4").exists() and (storage_base / "renders" / rid / "thumbnail.jpg").exists()
  assert marked == [(rid, "deleted", "user_deleted")]


@pytest.mark.asyncio
async def test_delete_file_refuses_another_account_and_an_already_gone_file(env, storage_base):
  store, state, client = env
  gone = await _done_render(store, storage_base, file_state="expired", with_file=False)
  assert client.delete(f"/montage/videos/{gone}/file").status_code == 409
  mine = await _done_render(store, storage_base)
  state["user"] = OTHER
  assert client.delete(f"/montage/videos/{mine}/file").status_code == 404
