"""routers/montage.py — config, presets, polices, validation. Chaque
endpoint a un test de visibilité : aucun coût ni token, quel que soit le
statut admin de l'appelant."""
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
  monkeypatch.setattr("app.routers.montage.load_limits", fake_limits)
  app.dependency_overrides[require_auth] = lambda: request.param
  yield TestClient(app)
  app.dependency_overrides.clear()


def test_config_lists_formats_fonts_and_limits(client):
  body = client.get("/montage/config").json()
  assert {"width": 1080, "height": 1920} in body["canvas_formats"]
  assert any(f["key"] == "montserrat" and f["url"] == "/montage/fonts/montserrat" for f in body["fonts"])
  assert body["variables"] == ["title", "channel", "rank", "index", "source_url"]
  _assert_no_cost_or_tokens(body)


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
  """16:9 dans tout le canevas 9:16 : le moteur rognerait au centre, la forme serait ignorée."""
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
