from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import clipper_store
from app.auth import require_auth
from app.routers import clipper as clipper_router
from app.services import yt_dlp
from patching import patch_package

FAKE_USER = {
  "id": "11111111-1111-1111-1111-111111111111",
  "username": "testuser",
  "is_admin": False,
  "features": ["clipper"],
}


@pytest.fixture
def client():
  app = FastAPI()
  app.include_router(clipper_router.router, prefix="/clipper")
  app.dependency_overrides[require_auth] = lambda: FAKE_USER
  return TestClient(app)


def _mock_remaining(monkeypatch, remaining: int):
  async def fake_remaining(user_id):
    return {
      "quota": 2, "bonus": 0, "analyses_succeeded": 2, "credits_consumed": 2, "clips_generated": 0,
      "minutes_analyzed": 0.0, "remaining": remaining,
      "period_start": date(2026, 11, 1), "period_end": date(2026, 12, 1),
    }
  async def fake_active(user_id):
    return None
  patch_package(monkeypatch, clipper_store, "db_get_active_source_for_user", fake_active)
  patch_package(monkeypatch, clipper_store, "db_get_quota_and_remaining", fake_remaining)


def test_quota_exhausted_blocks_launch_via_real_endpoint(client, monkeypatch):
  _mock_remaining(monkeypatch, remaining=0)

  calls = {"get_source_info": False, "record_launch": False, "create_source": False}

  async def fake_get_source_info(*a, **kw):
    calls["get_source_info"] = True
    raise AssertionError("ne doit jamais être appelé quand le quota est épuisé")

  async def fake_record_launch(*a, **kw):
    calls["record_launch"] = True

  async def fake_create_source(*a, **kw):
    calls["create_source"] = True

  monkeypatch.setattr(yt_dlp, "get_source_info", fake_get_source_info)
  patch_package(monkeypatch, clipper_store, "db_record_launch", fake_record_launch)
  patch_package(monkeypatch, clipper_store, "create_source", fake_create_source)

  resp = client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=abc"})

  assert resp.status_code == 402
  assert resp.json()["detail"]["code"] == "INSUFFICIENT_CREDITS"
  assert calls == {"get_source_info": False, "record_launch": False, "create_source": False}


def test_quota_exhausted_blocks_even_with_start_end_given(client, monkeypatch):
  _mock_remaining(monkeypatch, remaining=0)
  monkeypatch.setattr(yt_dlp, "get_source_info", lambda *a, **kw: (_ for _ in ()).throw(
    AssertionError("ne doit jamais être appelé"),
  ))

  resp = client.post(
    "/clipper/sources",
    json={"url": "https://www.youtube.com/watch?v=abc", "start": 10.0, "end": 90.0},
  )

  assert resp.status_code == 402
  assert resp.json()["detail"]["code"] == "INSUFFICIENT_CREDITS"


def test_quota_available_lets_the_request_proceed_past_the_gate(client, monkeypatch):
  _mock_remaining(monkeypatch, remaining=3)

  probe_called = {"value": False}

  async def fake_get_source_info(*a, **kw):
    probe_called["value"] = True
    raise RuntimeError("stop volontaire après le check quota")

  monkeypatch.setattr(yt_dlp, "get_source_info", fake_get_source_info)

  resp = client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=abc"})

  assert probe_called["value"] is True
  assert resp.status_code != 429
  assert resp.json()["detail"]["code"] == "SOURCE_UNSUPPORTED"
