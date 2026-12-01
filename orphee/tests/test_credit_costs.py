"""The credit cost of each action, returned before launching it (credit_costs.py, GET /clipper/costs).
The current consumption rule is not touched."""
import pytest
from fastapi.testclient import TestClient

from app import admin_settings, clipper_store, credit_costs
from app.auth import require_auth
from app.main import app
from app.routers import admin_settings as admin_router

USER = {"id": "11111111-1111-1111-1111-111111111111", "username": "alice", "is_admin": False}


@pytest.fixture
def settings(monkeypatch):
  """Simulated admin settings: `values` is what an admin would have set."""
  values: dict = {}

  async def get_effective(key, fallback, as_of=None):
    return values.get(key, fallback)

  monkeypatch.setattr(admin_settings, "get_effective", get_effective)
  return values


@pytest.fixture
def api(settings):
  app.dependency_overrides[require_auth] = lambda: USER
  yield TestClient(app)
  app.dependency_overrides.clear()


# ── Pur ─────────────────────────────────────────────────────────────────────

def test_the_defaults_match_what_is_really_charged_today():
  assert credit_costs.defaults() == {"analysis": 2, "render": 0, "subtitles_per_clip": 0, "download": 0}
  assert credit_costs.CHARGED_TODAY == {"analysis": True, "render": False, "subtitles_per_clip": False, "download": False}


def test_every_action_has_a_label_a_unit_and_a_setting_key():
  for action in credit_costs.ACTIONS:
    view = credit_costs.action_view(action, 2)
    assert view["credits"] == 2 and view["label"] and view["per"] and credit_costs.setting_key(action) == f"credit_cost_{action}"


def test_a_render_quote_adds_the_render_and_the_subtitles_of_each_subtitled_clip():
  table = {"analysis": 1, "render": 2, "subtitles_per_clip": 1, "download": 0}
  quote = credit_costs.quote_render(table, clips=5, subtitled_clips=3)
  assert quote["credits"] == 5 and quote["breakdown"] == [
    {"action": "render", "quantity": 1, "credits": 2}, {"action": "subtitles_per_clip", "quantity": 3, "credits": 3}]


# ── API ─────────────────────────────────────────────────────────────────────

def test_the_costs_are_returned_per_action_with_whether_they_are_charged(api):
  body = api.get("/clipper/costs").json()
  assert body["unit"] == "credits" and set(body["actions"]) == {"analysis", "render", "subtitles_per_clip", "download"}
  assert body["actions"]["analysis"] == {"credits": 2, "label": "Analyse IA d'une vidéo", "per": "minute", "charged": True}
  assert body["actions"]["render"]["credits"] == 0 and body["actions"]["render"]["charged"] is False
  assert "render_quote" not in body


def test_the_values_come_from_the_admin_settings_not_from_the_code(api, settings):
  settings.update({"credit_cost_analysis": 3, "credit_cost_render": 2, "credit_cost_subtitles_per_clip": 1})
  body = api.get("/clipper/costs", params={"clips": 4, "subtitled_clips": 2}).json()
  assert [body["actions"][a]["credits"] for a in ("analysis", "render", "subtitles_per_clip")] == [3, 2, 1]
  assert body["render_quote"]["credits"] == 2 + 1 * 2 and body["render_quote"]["clips"] == 4


def test_more_subtitled_clips_than_clips_is_capped(api):
  assert api.get("/clipper/costs", params={"clips": 2, "subtitled_clips": 9}).json()["render_quote"]["subtitled_clips"] == 2


def test_invalid_quantities_are_refused(api):
  assert api.get("/clipper/costs", params={"clips": -1}).status_code == 422
  assert api.get("/clipper/costs", params={"clips": 999}).status_code == 422


def test_the_costs_never_expose_dollars_or_tokens(api):
  dumped = api.get("/clipper/costs", params={"clips": 3}).text.lower()
  for forbidden in ("usd", "dollar", "token", "price", "prix"):
    assert forbidden not in dumped


async def test_the_cost_shown_in_the_config_and_in_confirmations_is_the_same_one(settings):
  """`credits_per_minute` (config) and the project confirmations' cost both go through `cost_of`."""
  settings["credit_cost_analysis"] = 4
  assert await credit_costs.cost_of("analysis") == 4
  import inspect
  from app.projects import service
  from app.routers import montage
  from app.projects import sources
  assert "credit_costs.cost_of" in inspect.getsource(sources._reanalysis_credits)
  assert "credit_costs.cost_of" in inspect.getsource(montage.get_montage_config)


# ── Admin settings and consumption ───────────────────────────────────────────

def test_the_cost_settings_exist_but_are_read_only():
  for action in credit_costs.ACTIONS:
    validator, fallback, active = admin_router._REGISTRY[credit_costs.setting_key(action)]
    assert active is False                                                       # read-only: a PUT is refused
    validator(0)
    with pytest.raises(ValueError):
      validator(-1)


def test_the_debit_never_recomputes_the_price():
  """The store debits the price fixed at launch (stored on the source): it never reads the cost settings."""
  with open(clipper_store.__file__, encoding="utf-8") as f:
    source = f.read()
  assert "credit_costs" not in source and "credit_cost_" not in source
