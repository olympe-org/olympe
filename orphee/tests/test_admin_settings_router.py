"""routers/admin_settings.py — câblage "active" (brief, suite tâche 4,
2026-11-18) : un réglage non câblé dans le pipeline (prompt, kill switches
téléchargement/rendu) ne doit jamais pouvoir être modifié tant qu'il n'a
aucun effet — refus explicite du PUT/rollback, et `active: false` visible
dans les listes. Appelle les fonctions de route directement (comme le
reste du projet ne teste pas les routeurs via TestClient) — `Depends(...)`
n'est qu'une valeur par défaut, jamais exécutée quand l'argument est
fourni explicitement."""
import pytest
from fastapi import HTTPException

from app.routers import admin_settings as router_mod

pytestmark = pytest.mark.asyncio

ADMIN = {"id": "00000000-0000-0000-0000-0000000000a1", "is_admin": True}


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture(autouse=True)
def no_real_db(monkeypatch):
  monkeypatch.setattr(router_mod.admin_settings, "get_current_row", _async_value(None))
  monkeypatch.setattr(router_mod.admin_settings, "set_value", _async_value(1))
  monkeypatch.setattr(router_mod.admin_settings, "rollback_to_version", _async_value(2))
  monkeypatch.setattr(router_mod.admin_settings, "list_versions", _async_value([]))
  monkeypatch.setattr(router_mod.admin_settings, "get_audit_log", _async_value([]))


async def test_active_keys_are_flagged_true_in_the_registry():
  for key in ("gemini_model", "gemini_input_price_per_m", "whisper_price_per_minute", "kill_switch_analyses"):
    _validator, _fallback, active = router_mod._registry_entry(key)
    assert active is True, f"'{key}' devrait être actif (câblé)"


async def test_not_yet_wired_keys_are_flagged_false_in_the_registry():
  for key in ("kill_switch_downloads", "clipper_prompt_detection"):
    _validator, _fallback, active = router_mod._registry_entry(key)
    assert active is False, f"'{key}' ne devrait pas encore être actif (pas câblé)"


async def test_list_settings_exposes_the_active_flag():
  rows = await router_mod.list_settings(ADMIN)
  by_key = {r["key"]: r for r in rows}
  assert by_key["gemini_model"]["active"] is True
  assert by_key["kill_switch_downloads"]["active"] is False
  assert by_key["clipper_prompt_detection"]["active"] is False


async def test_get_setting_exposes_the_active_flag():
  row = await router_mod.get_setting("kill_switch_downloads", ADMIN)
  assert row["active"] is False


async def test_kill_switch_renders_is_wired_by_the_montage_engine():
  row = await router_mod.get_setting("kill_switch_renders", ADMIN)
  assert row["active"] is True


async def test_montage_limits_are_adjustable_settings():
  row = await router_mod.get_setting("montage_max_clips", ADMIN)
  assert row["active"] is True and row["env_fallback"] == 20


async def test_put_on_an_inactive_key_is_refused_with_a_clear_message():
  body = router_mod.SetValueRequest(value=True)

  with pytest.raises(HTTPException) as exc_info:
    await router_mod.set_setting("kill_switch_downloads", body, ADMIN)

  assert exc_info.value.status_code == 409
  assert "aucun effet" in exc_info.value.detail


async def test_put_on_an_inactive_key_never_calls_set_value(monkeypatch):
  calls = []
  monkeypatch.setattr(router_mod.admin_settings, "set_value", lambda *a, **kw: calls.append(1))
  body = router_mod.SetValueRequest(value="un nouveau prompt")

  with pytest.raises(HTTPException):
    await router_mod.set_setting("clipper_prompt_detection", body, ADMIN)

  assert calls == []


async def test_rollback_on_an_inactive_key_is_refused():
  body = router_mod.RollbackRequest(version=1)

  with pytest.raises(HTTPException) as exc_info:
    await router_mod.rollback_setting("kill_switch_downloads", body, ADMIN)

  assert exc_info.value.status_code == 409


async def test_put_on_an_active_key_still_works():
  body = router_mod.SetValueRequest(value="gemini-3-pro-preview")

  result = await router_mod.set_setting("gemini_model", body, ADMIN)

  assert result == {"key": "gemini_model", "version": 1, "value": "gemini-3-pro-preview"}


async def test_rollback_on_an_active_key_still_works():
  body = router_mod.RollbackRequest(version=1)

  result = await router_mod.rollback_setting("gemini_model", body, ADMIN)

  assert result == {"key": "gemini_model", "version": 2}


async def test_put_on_a_price_key_validates_and_works():
  """Les prix sont désormais câblés (suite tâche 4) — un PUT dessus doit
  réussir comme n'importe quel autre réglage actif."""
  body = router_mod.SetValueRequest(value=2.5)

  result = await router_mod.set_setting("gemini_input_price_per_m", body, ADMIN)

  assert result["key"] == "gemini_input_price_per_m"
  assert result["value"] == 2.5


async def test_put_on_a_price_key_rejects_a_negative_value():
  body = router_mod.SetValueRequest(value=-1.0)

  with pytest.raises(HTTPException) as exc_info:
    await router_mod.set_setting("whisper_price_per_minute", body, ADMIN)

  assert exc_info.value.status_code == 400


async def test_storage_settings_are_exposed_validated_and_active():
  from app.storage.settings import SETTINGS
  assert {"storage_render_ttl_days", "storage_user_quota_gb", "render_daily_limit",
          "storage_purge_threshold_percent"} <= set(SETTINGS)
  for key in SETTINGS:
    assert router_mod._REGISTRY[key][2] is True


async def test_percent_thresholds_reject_out_of_range_values():
  validator = router_mod._REGISTRY["storage_block_threshold_percent"][0]
  validator(85)
  for bad in (0, 101, -5, "85", True):
    with pytest.raises(ValueError):
      validator(bad)
  with pytest.raises(ValueError):
    router_mod._REGISTRY["storage_render_ttl_days"][0](0)       # une durée de 0 jour supprimerait tout
  router_mod._REGISTRY["render_daily_limit"][0](0)               # 0 = illimité, valide
