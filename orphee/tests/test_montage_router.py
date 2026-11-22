"""routers/montage.py: config, presets, fonts, validation. Each endpoint has a visibility test:
no cost or token, whatever the caller's admin status."""
import json

import pytest
from fastapi.testclient import TestClient

from app.auth import require_auth
from app.main import app
from app.montage import limits as limits_module
from app.montage.limits import SceneLimits

from montage_fixtures import clip, scene, slot

USER = {"id": "u1", "is_admin": False, "username": "u"}
ADMIN = {"id": "a1", "is_admin": True, "username": "a"}
FORBIDDEN_KEYS = ("cost", "token", "price", "usd")


def _assert_no_cost_or_tokens(payload) -> None:
  dumped = json.dumps(payload).lower()
  for key in FORBIDDEN_KEYS:
    assert f'"{key}' not in dumped and f'_{key}' not in dumped, key


@pytest.fixture(params=[USER, ADMIN], ids=["user", "admin"])
def client(request, monkeypatch):
  async def fake_limits():
    return SceneLimits()

  async def value(*args, **kwargs):
    return 150 * 1024 * 1024

  async def zero(*args, **kwargs):
    return 2

  async def pinned(*args, **kwargs):
    return 3
  async def effective(key, fallback, as_of=None):          # admin settings: never the real database
    return fallback
  monkeypatch.setattr("app.routers.montage.load_limits", fake_limits)
  monkeypatch.setattr("app.credit_costs.admin_settings.get_effective", effective)
  monkeypatch.setattr("app.routers.montage.quota.used_bytes", value)
  monkeypatch.setattr("app.routers.montage.quota.renders_today", zero)
  monkeypatch.setattr("app.routers.montage.videos_store.count_pinned", pinned)
  app.dependency_overrides[require_auth] = lambda: request.param
  yield TestClient(app)
  app.dependency_overrides.clear()


def test_config_lists_formats_fonts_and_limits(client):
  body = client.get("/montage/config").json()
  assert {"width": 1080, "height": 1920} in body["canvas_formats"]
  assert any(f["key"] == "montserrat" and f["url"] == "/montage/fonts/montserrat" for f in body["fonts"])
  assert body["variables"] == ["title", "channel", "rank", "index", "source_url"]
  _assert_no_cost_or_tokens(body)


def test_config_carries_what_the_front_validates_upstream(client):
  body = client.get("/montage/config").json()
  assert body["subtitle_modes"] == ["karaoke_fill", "word_reveal", "active_word", "plain"]
  assert any(p["id"] == "top" for p in body["presets"])
  assert all(set(p) == {"id", "name", "description", "category"} for p in body["presets"])        # summaries: the detail is /montage/presets/{id}
  assert body["projects"]["types"] == ["download", "montage", "clips_ai"]
  assert body["projects"]["steps"] == ["source", "selection", "montage", "launch", "done"]
  assert body["projects"]["limits"]["max_sources"] == 20 and body["projects"]["limits"]["max_selections"] == 100
  assert body["analysis"]["credits_per_analysis"] == 1
  assert body["videos"]["share"] == {"durations": ["24h", "48h", "7d", "until_file_expires"], "default": "48h",
                                     "url_pattern": "https://vexia.studio/v/{token}"}
  assert body["user"]["pinned_count"] == 3 and body["user"]["pinned_max"] == 10
  assert body["user"]["storage_used_bytes"] == 150 * 1024 * 1024 and body["user"]["storage_quota_bytes"] == 2 * 1024 ** 3
  assert body["user"]["renders_today"] == 2 and body["user"]["daily_render_limit"] is None


def test_presets_list_and_detail(client):
  presets = client.get("/montage/presets").json()
  assert len(presets) >= 8
  _assert_no_cost_or_tokens(presets)
  assert client.get("/montage/presets/top").json()["id"] == "top"
  assert client.get("/montage/presets/nope").status_code == 404


def test_font_file_is_served_publicly():
  app.dependency_overrides.clear()
  response = TestClient(app).get("/montage/fonts/dejavu")
  assert response.status_code == 200
  assert response.headers["content-type"] == "font/ttf"
  assert TestClient(app).get("/montage/fonts/inconnue").status_code == 404


def test_validate_accepts_a_valid_scene(client):
  response = client.post("/montage/validate", json=scene())
  assert response.status_code == 200
  _assert_no_cost_or_tokens(response.json())


def test_validate_returns_catalogue_formatted_errors(client):
  response = client.post("/montage/validate", json=scene(clips=[clip(5, 1)]))
  assert response.status_code == 422
  detail = response.json()["detail"]
  assert detail["code"] == "SCENE_INVALID"
  assert detail["errors"] == [{"path": "timeline[0].source", "message": "La fin de l'extrait doit être après son début."}]
  _assert_no_cost_or_tokens(detail)


def test_validate_refuses_a_layer_whose_zone_does_not_have_the_shape_ratio(client):
  """16:9 over the whole 9:16 canvas: the engine would crop in the centre and the shape would be ignored."""
  full_canvas = {**slot("16:9"), "dest": {"x": 0, "y": 0, "w": 1, "h": 1}}
  response = client.post("/montage/validate", json=scene(clips=[clip(slots=[full_canvas])]))
  assert response.status_code == 422
  detail = response.json()["detail"]
  assert detail["code"] == "SCENE_INVALID"
  [error] = detail["errors"]
  assert error["path"] == "timeline[0].slots[0].dest"
  assert error["message"].startswith("La zone n'a pas le ratio de la forme 16:9")
  assert "h = 0.316406 avec w = 1" in error["message"]


def test_validate_accepts_the_corrected_zone(client):
  assert client.post("/montage/validate", json=scene(clips=[clip(slots=[slot("16:9")])])).status_code == 200


def test_limits_loader_reads_admin_overrides(monkeypatch):
  async def fake_get_effective(key, fallback, as_of=None):
    return 3 if key == "montage_max_clips" else fallback
  monkeypatch.setattr(limits_module.admin_settings, "get_effective", fake_get_effective)
  import asyncio
  loaded = asyncio.run(limits_module.load_limits())
  assert loaded.max_clips == 3 and isinstance(loaded.max_clips, int)


def test_preview_returns_a_png_of_the_canvas_size(client):
  from io import BytesIO
  from PIL import Image
  response = client.post("/montage/preview", json={"scene": scene(clips=[clip(0, 2), clip(0, 2)]), "at": 2.5})
  assert response.status_code == 200
  assert response.headers["content-type"] == "image/png"
  assert Image.open(BytesIO(response.content)).size == (1080, 1920)
  assert "cost" not in response.headers.get("x-montage-warnings", "")


def test_preview_with_invalid_scene_is_rejected(client):
  response = client.post("/montage/preview", json={"scene": scene(clips=[]), "at": 0})
  assert response.status_code == 422
  assert response.json()["detail"]["code"] == "SCENE_INVALID"


def test_preview_refuses_a_layer_whose_zone_does_not_have_the_shape_ratio(client):
  wrong = {**slot("16:9"), "dest": {"x": 0, "y": 0, "w": 1, "h": 1}}
  response = client.post("/montage/preview", json={"scene": scene(clips=[clip(0, 2, slots=[wrong])]), "at": 0})
  assert response.status_code == 422
  assert response.json()["detail"]["errors"][0]["path"] == "timeline[0].slots[0].dest"


def test_preview_of_someone_elses_moment_is_refused(client, monkeypatch):
  async def foreign_moment(moment_id):
    return {"user_id": "someone-else"}
  monkeypatch.setattr("app.montage.moments.clipper_store.db_get_moment_for_montage", foreign_moment)
  response = client.post("/montage/preview", json={"scene": scene(clips=[clip(source_type="moment")]), "at": 0})
  if client.app.dependency_overrides[require_auth]()["is_admin"]:
    assert response.status_code != 422 or response.json()["detail"]["code"] != "SOURCE_UNAVAILABLE"
  else:
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "SOURCE_UNAVAILABLE"
