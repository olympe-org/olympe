"""Security of the history and thumbnail endpoints: an account must never be able to read, or even
guess the existence of, another account's data, and the path served for a thumbnail must never escape
the storage folder (directory traversal)."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import clipper_store, media_access, media_tokens, task_queue
from app.auth import require_auth
from app.routers import clipper as clipper_router

ME = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"

FAKE_USER = {"id": ME, "username": "me", "is_admin": False, "features": ["clipper"]}
FAKE_ADMIN = {"id": ME, "username": "me", "is_admin": True, "features": ["clipper"]}


def _client(user: dict) -> TestClient:
  app = FastAPI()
  app.include_router(clipper_router.router, prefix="/clipper")
  app.dependency_overrides[require_auth] = lambda: user
  return TestClient(app)


OTHERS_SOURCE = {
  "id": "s1", "user_id": OTHER, "status": "analyzed", "title": "t", "platform": "youtube",
  "url": "https://www.youtube.com/watch?v=abc", "purged_at": None,
  "requested_start_seconds": 0.0, "requested_end_seconds": 10.0,
  "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
}


def test_history_detail_of_other_account_source_is_404_not_403(monkeypatch):
  monkeypatch.setattr(clipper_store, "get_source", lambda sid: None)
  async def fake_db_get_source(sid):
    return dict(OTHERS_SOURCE)
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)

  resp = _client(FAKE_USER).get("/clipper/history/s1")

  assert resp.status_code == 404
  assert "introuvable" in resp.json()["detail"].lower()


def test_history_detail_of_own_source_succeeds(monkeypatch):
  mine = {**OTHERS_SOURCE, "user_id": ME}
  monkeypatch.setattr(clipper_store, "get_source", lambda sid: None)
  async def fake_db_get_source(sid):
    return dict(mine)
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)
  async def fake_get_moments(sid):
    return []
  monkeypatch.setattr(clipper_store, "db_get_moments", fake_get_moments)
  monkeypatch.setattr(clipper_store, "db_get_rejected_moments", fake_get_moments)

  resp = _client(FAKE_USER).get("/clipper/history/s1")

  assert resp.status_code == 200


def test_history_detail_admin_can_read_any_account(monkeypatch):
  monkeypatch.setattr(clipper_store, "get_source", lambda sid: None)
  async def fake_db_get_source(sid):
    return dict(OTHERS_SOURCE)
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)
  async def fake_get_moments(sid):
    return []
  monkeypatch.setattr(clipper_store, "db_get_moments", fake_get_moments)
  monkeypatch.setattr(clipper_store, "db_get_rejected_moments", fake_get_moments)
  monkeypatch.setattr(clipper_store, "db_get_step_history", fake_get_moments)
  monkeypatch.setattr(clipper_store, "db_get_gemini_runs", fake_get_moments)
  async def fake_get_task(*a, **kw):
    return None
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", fake_get_task)

  resp = _client(FAKE_ADMIN).get("/clipper/history/s1")

  assert resp.status_code == 200


def test_history_list_user_id_param_refused_for_non_admin(monkeypatch):
  async def fail_if_called(*a, **kw):
    raise AssertionError("ne doit jamais être appelé : refusé avant toute lecture")
  monkeypatch.setattr(clipper_store, "db_list_history", fail_if_called)
  monkeypatch.setattr(clipper_store, "db_count_history", fail_if_called)

  resp = _client(FAKE_USER).get(f"/clipper/history?user_id={OTHER}")

  assert resp.status_code == 403


def test_history_list_user_id_param_honoured_for_admin(monkeypatch):
  seen = {}
  async def fake_list(user_id, limit, offset):
    seen["user_id"] = user_id
    return []
  async def fake_count(user_id):
    return 0
  monkeypatch.setattr(clipper_store, "db_list_history", fake_list)
  monkeypatch.setattr(clipper_store, "db_count_history", fake_count)

  resp = _client(FAKE_ADMIN).get(f"/clipper/history?user_id={OTHER}")

  assert resp.status_code == 200
  assert seen["user_id"] == OTHER


def test_history_list_without_user_id_uses_caller_account(monkeypatch):
  seen = {}
  async def fake_list(user_id, limit, offset):
    seen["user_id"] = user_id
    return []
  async def fake_count(user_id):
    return 0
  monkeypatch.setattr(clipper_store, "db_list_history", fake_list)
  monkeypatch.setattr(clipper_store, "db_count_history", fake_count)

  resp = _client(FAKE_USER).get("/clipper/history")

  assert resp.status_code == 200
  assert seen["user_id"] == ME


def _thumbnail_url(moment_id="m1", user_id=ME):
  """A thumbnail's signed URL (the token is tied to the user AND to the moment)."""
  return f"/clipper/moments/{moment_id}/thumbnail?token=" + media_tokens.create_media_token(
    user_id, media_tokens.KIND_MOMENT_THUMBNAIL, moment_id, 1, 0)[0]


@pytest.fixture(autouse=True)
def token_user(monkeypatch):
  async def load_token_user(token):
    return {"id": ME, "token_version": 0, "is_admin": False}
  monkeypatch.setattr(media_tokens, "load_token_user", load_token_user)


OTHERS_MOMENT = {"id": "m1", "thumbnail_path": "/storage/jobs/x/clipper/s1/thumbnails/content_0.jpg", "user_id": OTHER, "purged_at": None}


def test_thumbnail_of_other_account_moment_is_404_not_403(monkeypatch):
  """With a session JWT: 404 (existence is not revealed). With a signed URL of the WRONG account: 403 (the token is tied to its owner)."""
  async def fake_get_moment(moment_id):
    return dict(OTHERS_MOMENT)
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  async def fake_require_auth(credentials, conn):
    return FAKE_USER
  monkeypatch.setattr(media_access, "require_auth", fake_require_auth)
  client = _client(FAKE_USER)
  resp = client.get("/clipper/moments/m1/thumbnail", headers={"Authorization": "Bearer session"})
  assert resp.status_code == 404
  assert "introuvable" in resp.json()["detail"].lower()
  assert client.get(_thumbnail_url()).status_code == 403
  assert client.get("/clipper/moments/m1/thumbnail").status_code == 401          # ni jeton ni JWT


def test_a_thumbnail_token_is_refused_for_another_moment_or_another_usage(monkeypatch):
  async def fake_get_moment(moment_id):
    return {"id": moment_id, "thumbnail_path": "/nowhere", "user_id": ME, "purged_at": None}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)
  client = _client(FAKE_USER)
  other_moment = _thumbnail_url("m2").replace("m2", "m1")                           # m2's token presented for m1
  assert client.get(other_moment).status_code == 403
  video_token = media_tokens.create_media_token(ME, media_tokens.KIND_RENDER_FILE, "m1", 1, 0)[0]
  assert client.get(f"/clipper/moments/m1/thumbnail?token={video_token}").status_code == 403


def test_thumbnail_path_traversal_outside_storage_root_is_blocked(monkeypatch, tmp_path, storage_base):
  storage_base.mkdir(parents=True, exist_ok=True)
  outside_dir = tmp_path / "outside"
  outside_dir.mkdir()
  secret = outside_dir / "secret.jpg"
  secret.write_bytes(b"not a real jpeg, but a real file")

  async def fake_get_moment(moment_id):
    return {"id": "m1", "thumbnail_path": str(secret), "user_id": ME, "purged_at": None}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get(_thumbnail_url())

  assert resp.status_code == 404


def test_thumbnail_inside_storage_root_is_served(monkeypatch, tmp_path, storage_base):
  thumb = storage_base / "sources" / "s1" / "thumbnails"
  thumb.mkdir(parents=True)
  image = thumb / "content_0.jpg"
  image.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-bytes")

  async def fake_get_moment(moment_id):
    return {"id": "m1", "thumbnail_path": str(image), "user_id": ME, "purged_at": None}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get(_thumbnail_url())

  assert resp.status_code == 200
  assert resp.content == image.read_bytes()


def test_thumbnail_of_an_expired_source_is_still_served(monkeypatch, tmp_path, storage_base):
  """Thumbnails outlive the videos' expiry (48 h): `purged_at` only concerns the proxy, audio and 360p files."""
  storage_base.mkdir(parents=True, exist_ok=True)
  image = storage_base / "content_0.jpg"
  image.write_bytes(b"still here")

  async def fake_get_moment(moment_id):
    return {"id": "m1", "thumbnail_path": str(image), "user_id": ME, "purged_at": "2026-01-01T00:00:00Z"}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get(_thumbnail_url())

  assert resp.status_code == 200 and resp.content == b"still here"
