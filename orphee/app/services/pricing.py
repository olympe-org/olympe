from datetime import date

from .. import admin_settings
from ..config import (
  GEMINI_INPUT_PRICE_PER_M_PROMO, GEMINI_INPUT_PRICE_PER_M_STANDARD,
  GEMINI_OUTPUT_PRICE_PER_M_PROMO, GEMINI_OUTPUT_PRICE_PER_M_STANDARD,
  GEMINI_PROMO_END_DATE, GEMINI_TRANSLATE_INPUT_PRICE_PER_M, GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M,
  GEMINI_VERIFY_INPUT_PRICE_PER_M, GEMINI_VERIFY_OUTPUT_PRICE_PER_M,
  WHISPER_PRICE_PER_MINUTE,
)


def _env_gemini_prices(today: date | None = None) -> tuple[float, float]:
  """(prix input, prix output) env — promo avant GEMINI_PROMO_END_DATE,
  standard après. Repli utilisé seulement si aucun admin n'a réglé de prix
  en base (brief phase B, tâche 4 bis, 2026-11-18 — câblage des prix)."""
  cutoff = date.fromisoformat(GEMINI_PROMO_END_DATE)
  current = today or date.today()
  if current <= cutoff:
    return GEMINI_INPUT_PRICE_PER_M_PROMO, GEMINI_OUTPUT_PRICE_PER_M_PROMO
  return GEMINI_INPUT_PRICE_PER_M_STANDARD, GEMINI_OUTPUT_PRICE_PER_M_STANDARD


async def gemini_prices_per_million(today: date | None = None) -> tuple[float, float]:
  """(prix input, prix output) par million de tokens, au tarif EN VIGUEUR —
  réglage admin (orphee_admin_settings) si réglé au moins une fois, sinon
  repli env (promo/standard par date de coupure, comportement historique
  inchangé tant que personne n'a rien réglé).

  today : injectable pour les tests — ne joue que sur le REPLI env (un prix
  réglé en admin est toujours lu "maintenant", via
  admin_settings.get_effective ; voir sa sémantique effective_from pour
  recalculer un coût À UNE DATE PASSÉE si jamais nécessaire plus tard)."""
  env_input, env_output = _env_gemini_prices(today)
  input_price = await admin_settings.get_effective("gemini_input_price_per_m", env_input)
  output_price = await admin_settings.get_effective("gemini_output_price_per_m", env_output)
  return input_price, output_price


async def estimate_analysis_cost(
  gemini_input_tokens: int, gemini_output_tokens: int, whisper_minutes: float,
  gemini_thinking_tokens: int = 0, today: date | None = None,
) -> float:
  """Coût estimé d'une analyse — tokens Gemini (entrée/sortie séparés, prix
  différents) + minutes transcrites par Whisper.

  gemini_thinking_tokens : facturés au tarif de SORTIE (pas d'entrée) — c'est
  la règle Gemini pour les tokens de réflexion, vérifiée dans la conversation.
  """
  input_price, output_price = await gemini_prices_per_million(today)
  whisper_price = await admin_settings.get_effective("whisper_price_per_minute", WHISPER_PRICE_PER_MINUTE)
  gemini_cost = (
    (gemini_input_tokens / 1_000_000) * input_price
    + ((gemini_output_tokens + gemini_thinking_tokens) / 1_000_000) * output_price
  )
  whisper_cost = whisper_minutes * whisper_price
  return gemini_cost + whisper_cost


async def gemini_verify_prices_per_million() -> tuple[float, float]:
  """(prix input, prix output) de l'étape verify — modèle distinct de
  GEMINI_MODEL, pas de fenêtre promo (pas pertinent, pas annoncée pour ce
  modèle à ce jour). Réglage admin si réglé, sinon repli env."""
  input_price = await admin_settings.get_effective("gemini_verify_input_price_per_m", GEMINI_VERIFY_INPUT_PRICE_PER_M)
  output_price = await admin_settings.get_effective("gemini_verify_output_price_per_m", GEMINI_VERIFY_OUTPUT_PRICE_PER_M)
  return input_price, output_price


async def estimate_verify_cost(input_tokens: int, output_tokens: int, thinking_tokens: int = 0) -> float:
  """Coût de l'étape verify — toujours calculé et affiché À PART de
  cost_estimate (brief qualité point 2) : ce n'est pas la détection
  principale, et le modèle/tarif diffèrent."""
  input_price, output_price = await gemini_verify_prices_per_million()
  return (
    (input_tokens / 1_000_000) * input_price
    + ((output_tokens + thinking_tokens) / 1_000_000) * output_price
  )


async def estimate_translate_cost(input_tokens: int, output_tokens: int, thinking_tokens: int = 0) -> float:
  """Coût d'un appel de traduction (services/translate.py) — réglage admin
  si réglé, sinon GEMINI_TRANSLATE_*_PRICE_PER_M. Réflexion au tarif de sortie."""
  input_price = await admin_settings.get_effective("gemini_translate_input_price_per_m", GEMINI_TRANSLATE_INPUT_PRICE_PER_M)
  output_price = await admin_settings.get_effective("gemini_translate_output_price_per_m", GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M)
  return (
    (input_tokens / 1_000_000) * input_price
    + ((output_tokens + thinking_tokens) / 1_000_000) * output_price
  )
