"""Orchestration of the budget guard, with every dependency mocked."""
import pytest

from app.services import budget
from app.services.clipper_errors import ClipperError
from patching import patch_package

pytestmark = pytest.mark.asyncio


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


async def _passthrough_get_effective(key, fallback, as_of=None):
  return fallback


@pytest.fixture(autouse=True)
def no_caps_by_default(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 0.0)
  monkeypatch.setattr(budget, "BUDGET_MONTHLY_CAP_USD", 0.0)
  patch_package(monkeypatch, budget.clipper_store, "db_is_billing_kill_switch_active", _async_value(False))
  monkeypatch.setattr(budget.admin_settings, "get_effective", _passthrough_get_effective)


async def test_assert_launch_allowed_passes_when_everything_is_clear():
  await budget.assert_launch_allowed()


async def test_assert_launch_allowed_raises_when_kill_switch_active(monkeypatch):
  patch_package(monkeypatch, budget.clipper_store, "db_is_billing_kill_switch_active", _async_value(True))

  with pytest.raises(ClipperError) as exc_info:
    await budget.assert_launch_allowed()

  assert exc_info.value.code == "PROVIDER_BILLING_EXHAUSTED"


async def test_kill_switch_is_checked_before_budget_caps(monkeypatch):
  patch_package(monkeypatch, budget.clipper_store, "db_is_billing_kill_switch_active", _async_value(True))
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 1.0)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(999.0))

  with pytest.raises(ClipperError) as exc_info:
    await budget.assert_launch_allowed()

  assert exc_info.value.code == "PROVIDER_BILLING_EXHAUSTED"


async def test_check_budget_caps_returns_none_when_disabled(monkeypatch):
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(1_000_000.0))

  assert await budget.check_budget_caps() is None


async def test_daily_cap_reached_returns_budget_cap_reached(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(10.0))
  patch_package(monkeypatch, budget.task_queue, "claim_alert", _async_value(False))

  err = await budget.check_budget_caps()

  assert err is not None
  assert err.code == "BUDGET_CAP_REACHED"


async def test_daily_cap_not_reached_returns_none(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(9.99))

  assert await budget.check_budget_caps() is None


async def test_monthly_cap_checked_when_daily_cap_disabled(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_MONTHLY_CAP_USD", 500.0)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(500.0))
  patch_package(monkeypatch, budget.task_queue, "claim_alert", _async_value(False))

  err = await budget.check_budget_caps()

  assert err is not None
  assert err.code == "BUDGET_CAP_REACHED"


async def test_budget_cap_reached_sends_a_deduplicated_admin_alert(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(10.0))
  patch_package(monkeypatch, budget.task_queue, "claim_alert", _async_value(True))
  sent = []
  monkeypatch.setattr(budget, "send_budget_cap_alert", lambda resource, spent, cap: sent.append(resource) or _async_value(None)())

  await budget.check_budget_caps()

  assert sent == [budget._RESOURCE_DAILY_CAP]   # first claim of the day


async def test_budget_cap_reached_skips_alert_when_already_sent_recently(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(10.0))
  patch_package(monkeypatch, budget.task_queue, "claim_alert", _async_value(False))
  sent = []
  monkeypatch.setattr(budget, "send_budget_cap_alert", lambda resource, spent, cap: sent.append(resource) or _async_value(None)())

  await budget.check_budget_caps()

  assert sent == []


async def test_assert_launch_allowed_raises_when_manual_kill_switch_active(monkeypatch):
  async def fake_get_effective(key, fallback, as_of=None):
    return True if key == "kill_switch_analyses" else fallback
  monkeypatch.setattr(budget.admin_settings, "get_effective", fake_get_effective)

  with pytest.raises(ClipperError) as exc_info:
    await budget.assert_launch_allowed()

  assert exc_info.value.code == "PROVIDER_BILLING_EXHAUSTED"


async def test_assert_launch_allowed_passes_when_manual_kill_switch_inactive(monkeypatch):
  async def fake_get_effective(key, fallback, as_of=None):
    return False if key == "kill_switch_analyses" else fallback
  monkeypatch.setattr(budget.admin_settings, "get_effective", fake_get_effective)

  await budget.assert_launch_allowed()


async def test_admin_set_daily_cap_overrides_env_fallback(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 0.0)

  async def fake_get_effective(key, fallback, as_of=None):
    return 5.0 if key == "budget_daily_cap_usd" else fallback
  monkeypatch.setattr(budget.admin_settings, "get_effective", fake_get_effective)
  patch_package(monkeypatch, budget.clipper_store, "db_get_global_cost_since", _async_value(5.0))
  patch_package(monkeypatch, budget.task_queue, "claim_alert", _async_value(False))

  err = await budget.check_budget_caps()

  assert err is not None
  assert err.code == "BUDGET_CAP_REACHED"
