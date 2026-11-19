"""services/budget.py — garde-fou argent (brief phase B, tâche 3,
2026-11-18). Tout mocké (clipper_store/task_queue/email) : seule la
logique d'orchestration (quel plafond gagne, quand alerter) est sous test
ici — les vraies sommes/lignes sont testées dans
test_clipper_billing_and_budget.py."""
import pytest

from app.services import budget
from app.services.clipper_errors import ClipperError

pytestmark = pytest.mark.asyncio


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


async def _passthrough_get_effective(key, fallback, as_of=None):
  """Tâche 4 : budget.py consulte admin_settings avant son propre repli env
  var (BUDGET_*_CAP_USD) — ici, aucun admin n'a rien réglé, le repli (2e
  argument) fait foi, exactement comme le vrai admin_settings.get_effective
  le ferait sans ligne en base."""
  return fallback


@pytest.fixture(autouse=True)
def no_caps_by_default(monkeypatch):
  """Base saine : disjoncteurs fermés, aucun plafond configuré (comportement
  par défaut en prod tant qu'un admin n'a rien réglé) — chaque test
  override seulement ce qu'il veut exercer."""
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 0.0)
  monkeypatch.setattr(budget, "BUDGET_MONTHLY_CAP_USD", 0.0)
  monkeypatch.setattr(budget.clipper_store, "db_is_billing_kill_switch_active", _async_value(False))
  monkeypatch.setattr(budget.admin_settings, "get_effective", _passthrough_get_effective)


async def test_assert_launch_allowed_passes_when_everything_is_clear():
  await budget.assert_launch_allowed()  # ne lève rien


async def test_assert_launch_allowed_raises_when_kill_switch_active(monkeypatch):
  monkeypatch.setattr(budget.clipper_store, "db_is_billing_kill_switch_active", _async_value(True))

  with pytest.raises(ClipperError) as exc_info:
    await budget.assert_launch_allowed()

  assert exc_info.value.code == "PROVIDER_BILLING_EXHAUSTED"


async def test_kill_switch_is_checked_before_budget_caps(monkeypatch):
  """Les deux pourraient être vrais en même temps — le disjoncteur de
  facturation prime (message plus précis sur la cause réelle)."""
  monkeypatch.setattr(budget.clipper_store, "db_is_billing_kill_switch_active", _async_value(True))
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 1.0)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(999.0))

  with pytest.raises(ClipperError) as exc_info:
    await budget.assert_launch_allowed()

  assert exc_info.value.code == "PROVIDER_BILLING_EXHAUSTED"


async def test_check_budget_caps_returns_none_when_disabled(monkeypatch):
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(1_000_000.0))

  assert await budget.check_budget_caps() is None  # 0 = désactivé, quelle que soit la dépense


async def test_daily_cap_reached_returns_budget_cap_reached(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(10.0))
  monkeypatch.setattr(budget.task_queue, "circuit_breaker_should_alert", _async_value(False))

  err = await budget.check_budget_caps()

  assert err is not None
  assert err.code == "BUDGET_CAP_REACHED"


async def test_daily_cap_not_reached_returns_none(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(9.99))

  assert await budget.check_budget_caps() is None


async def test_monthly_cap_checked_when_daily_cap_disabled(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_MONTHLY_CAP_USD", 500.0)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(500.0))
  monkeypatch.setattr(budget.task_queue, "circuit_breaker_should_alert", _async_value(False))

  err = await budget.check_budget_caps()

  assert err is not None
  assert err.code == "BUDGET_CAP_REACHED"


async def test_budget_cap_reached_sends_a_deduplicated_admin_alert(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(10.0))
  monkeypatch.setattr(budget.task_queue, "circuit_breaker_should_alert", _async_value(True))
  sent = []
  monkeypatch.setattr(budget, "send_budget_cap_alert", lambda resource: sent.append(resource) or _async_value(None)())

  await budget.check_budget_caps()

  assert sent == [budget._RESOURCE_DAILY_CAP]


async def test_budget_cap_reached_skips_alert_when_already_sent_recently(monkeypatch):
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 10.0)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(10.0))
  monkeypatch.setattr(budget.task_queue, "circuit_breaker_should_alert", _async_value(False))
  sent = []
  monkeypatch.setattr(budget, "send_budget_cap_alert", lambda resource: sent.append(resource) or _async_value(None)())

  await budget.check_budget_caps()

  assert sent == []


# ── Tâche 4 : réglages admin (prime sur le repli env var) ───────────────────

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

  await budget.assert_launch_allowed()  # ne lève rien


async def test_admin_set_daily_cap_overrides_env_fallback(monkeypatch):
  """Un plafond réglé en admin (tâche 4) doit primer sur BUDGET_DAILY_CAP_USD
  (tâche 3, env) même si ce dernier vaut 0 (désactivé) — exactement le
  comportement de admin_settings.get_effective : DB si réglée, sinon repli."""
  monkeypatch.setattr(budget, "BUDGET_DAILY_CAP_USD", 0.0)  # désactivé côté env

  async def fake_get_effective(key, fallback, as_of=None):
    return 5.0 if key == "budget_daily_cap_usd" else fallback
  monkeypatch.setattr(budget.admin_settings, "get_effective", fake_get_effective)
  monkeypatch.setattr(budget.clipper_store, "db_get_global_cost_since", _async_value(5.0))
  monkeypatch.setattr(budget.task_queue, "circuit_breaker_should_alert", _async_value(False))

  err = await budget.check_budget_caps()

  assert err is not None
  assert err.code == "BUDGET_CAP_REACHED"
