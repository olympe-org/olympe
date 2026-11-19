from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import clipper_store
from app.auth import require_auth
from app.routers import clipper as clipper_router
from app.services import yt_dlp

FAKE_USER = {
  "id": "11111111-1111-1111-1111-111111111111",
  "username": "testuser",
  "is_admin": False,
  "features": ["clipper"],
}


@pytest.fixture
def client():
  # App minimale (juste le router clipper) : évite de déclencher le
  # startup de main.app, qui tape la vraie DB au démarrage.
  app = FastAPI()
  app.include_router(clipper_router.router, prefix="/clipper")
  app.dependency_overrides[require_auth] = lambda: FAKE_USER
  return TestClient(app)


def _mock_remaining(monkeypatch, remaining: int):
  async def fake_remaining(user_id):
    return {
      "quota": 2, "bonus": 0, "analyses_succeeded": 2, "clips_generated": 0,
      "minutes_analyzed": 0.0, "remaining": remaining,
      "period_start": date(2026, 11, 1), "period_end": date(2026, 12, 1),
    }
  async def fake_active(user_id):
    return None
  monkeypatch.setattr(clipper_store, "db_get_active_source_for_user", fake_active)
  monkeypatch.setattr(clipper_store, "db_get_quota_and_remaining", fake_remaining)


def test_quota_exhausted_blocks_launch_via_real_endpoint(client, monkeypatch):
  """Preuve par l'endpoint réel, pas seulement par la fonction de décompte :
  POST /clipper/sources doit refuser AVANT tout appel réseau ou toute
  écriture (yt_dlp, db_record_launch, create_source jamais appelés)."""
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
  monkeypatch.setattr(clipper_store, "db_record_launch", fake_record_launch)
  monkeypatch.setattr(clipper_store, "create_source", fake_create_source)

  resp = client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=abc"})

  assert resp.status_code == 429
  assert resp.json()["detail"]["code"] == "QUOTA_EXCEEDED"
  assert calls == {"get_source_info": False, "record_launch": False, "create_source": False}


def test_quota_exhausted_blocks_even_with_start_end_given(client, monkeypatch):
  """Même blocage quand une plage précise est demandée, pas seulement en
  vidéo entière — le check quota est totalement indépendant du contenu."""
  _mock_remaining(monkeypatch, remaining=0)
  monkeypatch.setattr(yt_dlp, "get_source_info", lambda *a, **kw: (_ for _ in ()).throw(
    AssertionError("ne doit jamais être appelé"),
  ))

  resp = client.post(
    "/clipper/sources",
    json={"url": "https://www.youtube.com/watch?v=abc", "start": 10.0, "end": 90.0},
  )

  assert resp.status_code == 429
  assert resp.json()["detail"]["code"] == "QUOTA_EXCEEDED"


def test_quota_available_lets_the_request_proceed_past_the_gate(client, monkeypatch):
  """Avec du crédit restant, la requête doit dépasser le check quota et
  atteindre l'étape suivante (probe yt-dlp) — preuve que le gate n'est pas
  bloquant par erreur dans le cas normal."""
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
