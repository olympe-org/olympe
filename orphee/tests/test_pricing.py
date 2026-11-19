from datetime import date

import pytest

from app.services import pricing
from app.services.pricing import estimate_analysis_cost, gemini_prices_per_million

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def no_real_db_for_admin_prices(monkeypatch):
  """Tâche 4 bis, 2026-11-18 (câblage des prix) : gemini_prices_per_million/
  estimate_analysis_cost consultent désormais admin_settings AVANT leur
  repli env/promo — ces tests visent le calcul PUR (coupure promo/
  standard, arithmétique des tokens), pas l'intégration admin_settings
  (testée à part, voir test_admin_settings_price_wiring.py) : jamais de
  vraie connexion DB ici, repli direct sur la valeur env passée."""
  async def passthrough(key, fallback, as_of=None):
    return fallback
  monkeypatch.setattr(pricing.admin_settings, "get_effective", passthrough)


async def test_promo_prices_before_cutoff():
  input_price, output_price = await gemini_prices_per_million(today=date(2026, 12, 31))
  assert input_price == 0.75
  assert output_price == 3.75


async def test_standard_prices_after_cutoff():
  input_price, output_price = await gemini_prices_per_million(today=date(2027, 1, 1))
  assert input_price == 1.50
  assert output_price == 7.50


async def test_estimate_cost_uses_distinct_input_output_prices():
  # 22 279 tokens Gemini, répartition arbitraire input/output, 3 min Whisper —
  # reproduit l'ordre de grandeur du vrai test en conversation.
  cost = await estimate_analysis_cost(
    gemini_input_tokens=20_000, gemini_output_tokens=2_279, whisper_minutes=3.0,
    today=date(2026, 12, 31),
  )
  expected = (20_000 / 1_000_000) * 0.75 + (2_279 / 1_000_000) * 3.75 + 3.0 * 0.006
  assert cost == expected
  assert cost > 0  # le bug original : ça sortait 0.0000 $


async def test_estimate_cost_is_never_zero_with_real_usage():
  cost = await estimate_analysis_cost(1000, 1000, 1.0)
  assert cost > 0


async def test_estimate_cost_zero_usage_is_zero():
  assert await estimate_analysis_cost(0, 0, 0.0) == 0.0


async def test_output_tokens_cost_more_than_input_tokens():
  # Le point du bug report : confondre les deux sous-estime fortement le coût.
  cost_as_input = await estimate_analysis_cost(10_000, 0, 0.0, today=date(2026, 12, 31))
  cost_as_output = await estimate_analysis_cost(0, 10_000, 0.0, today=date(2026, 12, 31))
  assert cost_as_output > cost_as_input


async def test_thinking_tokens_billed_at_output_rate():
  cost_with_thinking = await estimate_analysis_cost(
    0, 0, 0.0, gemini_thinking_tokens=10_000, today=date(2026, 12, 31),
  )
  cost_as_output = await estimate_analysis_cost(0, 10_000, 0.0, today=date(2026, 12, 31))
  assert cost_with_thinking == cost_as_output


async def test_thinking_tokens_added_on_top_of_output_tokens():
  base = await estimate_analysis_cost(0, 10_000, 0.0, today=date(2026, 12, 31))
  with_thinking = await estimate_analysis_cost(0, 10_000, 0.0, gemini_thinking_tokens=5_000, today=date(2026, 12, 31))
  assert with_thinking > base


async def test_thinking_tokens_default_to_zero():
  assert await estimate_analysis_cost(1000, 1000, 1.0) == await estimate_analysis_cost(1000, 1000, 1.0, gemini_thinking_tokens=0)
