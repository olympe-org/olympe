"""Sécurité des endpoints historique/miniature : un compte ne doit jamais
pouvoir lire ni deviner l'existence des données d'un autre compte, et le
chemin servi pour une miniature ne doit jamais pouvoir sortir du dossier de
stockage (traversée de répertoire)."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import clipper_store, task_queue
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


OTHERS_MOMENT = {"id": "m1", "thumbnail_path": "/storage/jobs/x/clipper/s1/thumbnails/content_0.jpg", "user_id": OTHER, "purged_at": None}


def test_thumbnail_of_other_account_moment_is_404_not_403(monkeypatch):
  async def fake_get_moment(moment_id):
    return dict(OTHERS_MOMENT)
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get("/clipper/moments/m1/thumbnail")

  assert resp.status_code == 404
  assert "introuvable" in resp.json()["detail"].lower()


def test_thumbnail_path_traversal_outside_storage_root_is_blocked(monkeypatch, tmp_path):
  storage_root = tmp_path / "storage"
  storage_root.mkdir()
  outside_dir = tmp_path / "outside"
  outside_dir.mkdir()
  secret = outside_dir / "secret.jpg"
  secret.write_bytes(b"not a real jpeg, but a real file")

  monkeypatch.setattr(clipper_router, "STORAGE_ROOT", str(storage_root))
  async def fake_get_moment(moment_id):
    return {"id": "m1", "thumbnail_path": str(secret), "user_id": ME, "purged_at": None}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get("/clipper/moments/m1/thumbnail")

  assert resp.status_code == 404


def test_thumbnail_inside_storage_root_is_served(monkeypatch, tmp_path):
  storage_root = tmp_path / "storage"
  storage_root.mkdir()
  thumb = storage_root / "jobs" / "u1" / "clipper" / "s1" / "thumbnails"
  thumb.mkdir(parents=True)
  image = thumb / "content_0.jpg"
  image.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-bytes")

  monkeypatch.setattr(clipper_router, "STORAGE_ROOT", str(storage_root))
  async def fake_get_moment(moment_id):
    return {"id": "m1", "thumbnail_path": str(image), "user_id": ME, "purged_at": None}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get("/clipper/moments/m1/thumbnail")

  assert resp.status_code == 200
  assert resp.content == image.read_bytes()


def test_thumbnail_purged_source_is_404_even_if_file_still_on_disk(monkeypatch, tmp_path):
  """Le fichier peut encore exister physiquement (purge partielle, course) —
  purged_at=non-null doit suffire à le considérer indisponible."""
  storage_root = tmp_path / "storage"
  storage_root.mkdir()
  image = storage_root / "content_0.jpg"
  image.write_bytes(b"still here")

  monkeypatch.setattr(clipper_router, "STORAGE_ROOT", str(storage_root))
  async def fake_get_moment(moment_id):
    return {"id": "m1", "thumbnail_path": str(image), "user_id": ME, "purged_at": "2026-01-01T00:00:00Z"}
  monkeypatch.setattr(clipper_store, "db_get_moment_with_owner", fake_get_moment)

  resp = _client(FAKE_USER).get("/clipper/moments/m1/thumbnail")

  assert resp.status_code == 404
