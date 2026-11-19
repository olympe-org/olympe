"""Câblage des prix sur les réglages admin (brief, suite tâche 4,
2026-11-18) : "les prix non câblés ne doivent pas être modifiables tant
qu'ils n'ont aucun effet. Câble les prix (lecture du prix en vigueur au
moment de l'appel)." Tests d'intégration PostgreSQL RÉELLE (comme
test_admin_settings.py) — on vérifie le VRAI effet bout en bout, pas un
mock de admin_settings.get_effective."""
import uuid

import psycopg
import pytest

from app import admin_settings
from app.config import DATABASE_URL
from app.services import pricing

pytestmark = pytest.mark.asyncio

ADMIN_ID = "00000000-0000-0000-0000-0000000000a1"

_PRICE_KEYS = [
  "gemini_input_price_per_m", "gemini_output_price_per_m", "whisper_price_per_minute",
  "gemini_verify_input_price_per_m", "gemini_verify_output_price_per_m",
]


async def _db_available() -> bool:
  try:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, connect_timeout=2):
      return True
  except Exception:
    return False


@pytest.fixture(autouse=True)
async def real_db_and_cleanup():
  if not await _db_available():
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL — test d'intégration.")
  admin_settings._cache.clear()
  yield
  async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
    for key in _PRICE_KEYS:
      await conn.execute("DELETE FROM orphee_admin_settings WHERE setting_key = %s", (key,))
      await conn.execute("DELETE FROM orphee_admin_settings_audit WHERE setting_key = %s", (key,))
    await conn.commit()
  admin_settings._cache.clear()


async def test_gemini_input_price_uses_env_fallback_when_never_set():
  input_price, _ = await pricing.gemini_prices_per_million()
  assert input_price in (0.75, 1.50)  # promo ou standard selon la date — jamais une valeur admin inexistante


async def test_admin_set_gemini_input_price_overrides_env_fallback():
  await admin_settings.set_value("gemini_input_price_per_m", 9.99, ADMIN_ID)

  input_price, _ = await pricing.gemini_prices_per_million()

  assert input_price == 9.99


async def test_admin_set_gemini_output_price_overrides_env_fallback():
  await admin_settings.set_value("gemini_output_price_per_m", 42.0, ADMIN_ID)

  _, output_price = await pricing.gemini_prices_per_million()

  assert output_price == 42.0


async def test_admin_set_whisper_price_overrides_env_fallback_in_estimate_analysis_cost():
  await admin_settings.set_value("whisper_price_per_minute", 1.0, ADMIN_ID)

  cost = await pricing.estimate_analysis_cost(0, 0, whisper_minutes=2.0)

  assert cost == pytest.approx(2.0)  # 2 min * 1.0 $/min, pas le tarif env (0.006)


async def test_admin_set_verify_prices_override_env_fallback():
  await admin_settings.set_value("gemini_verify_input_price_per_m", 5.0, ADMIN_ID)
  await admin_settings.set_value("gemini_verify_output_price_per_m", 10.0, ADMIN_ID)

  cost = await pricing.estimate_verify_cost(1_000_000, 1_000_000, 0)

  assert cost == pytest.approx(15.0)  # 1M*5.0/M + 1M*10.0/M


async def test_estimate_analysis_cost_uses_admin_price_for_both_input_and_output():
  await admin_settings.set_value("gemini_input_price_per_m", 1.0, ADMIN_ID)
  await admin_settings.set_value("gemini_output_price_per_m", 2.0, ADMIN_ID)
  await admin_settings.set_value("whisper_price_per_minute", 0.0, ADMIN_ID)

  cost = await pricing.estimate_analysis_cost(1_000_000, 1_000_000, whisper_minutes=0.0)

  assert cost == pytest.approx(3.0)  # 1M*1.0/M + 1M*2.0/M
