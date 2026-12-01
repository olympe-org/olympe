from datetime import date

from .. import admin_settings, llm_mode
from ..config import (
  GEMINI_INPUT_PRICE_PER_M_PROMO, GEMINI_INPUT_PRICE_PER_M_STANDARD,
  GEMINI_OUTPUT_PRICE_PER_M_PROMO, GEMINI_OUTPUT_PRICE_PER_M_STANDARD,
  GEMINI_PROMO_END_DATE, GEMINI_TRANSLATE_INPUT_PRICE_PER_M, GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M,
  GEMINI_VERIFY_INPUT_PRICE_PER_M, GEMINI_VERIFY_OUTPUT_PRICE_PER_M,
  WHISPER_PRICE_PER_MINUTE,
)


def _env_gemini_prices(today: date | None = None) -> tuple[float, float]:
  """(input, output) rates from the environment: promo before GEMINI_PROMO_END_DATE, standard after.
  Only used when no admin set a rate."""
  cutoff = date.fromisoformat(GEMINI_PROMO_END_DATE)
  current = today or date.today()
  if current <= cutoff:
    return GEMINI_INPUT_PRICE_PER_M_PROMO, GEMINI_OUTPUT_PRICE_PER_M_PROMO
  return GEMINI_INPUT_PRICE_PER_M_STANDARD, GEMINI_OUTPUT_PRICE_PER_M_STANDARD


async def gemini_prices_per_million(today: date | None = None) -> tuple[float, float]:
  """(input, output) rates per million tokens in force now: admin setting if ever set, else environment.

  today: injectable for tests; it only affects the environment fallback."""
  env_input, env_output = _env_gemini_prices(today)
  input_price = await admin_settings.get_effective("gemini_input_price_per_m", env_input)
  output_price = await admin_settings.get_effective("gemini_output_price_per_m", env_output)
  return input_price, output_price


async def estimate_analysis_cost(
  gemini_input_tokens: int, gemini_output_tokens: int, whisper_minutes: float,
  gemini_thinking_tokens: int = 0, today: date | None = None,
) -> float:
  """Estimated cost of an analysis: Gemini input and output tokens, which have different rates, plus
  Whisper minutes. Thinking tokens are billed at the OUTPUT rate."""
  if llm_mode.is_fake():
    return 0.0  # nothing is billed
  input_price, output_price = await gemini_prices_per_million(today)
  whisper_price = await admin_settings.get_effective("whisper_price_per_minute", WHISPER_PRICE_PER_MINUTE)
  gemini_cost = (
    (gemini_input_tokens / 1_000_000) * input_price
    + ((gemini_output_tokens + gemini_thinking_tokens) / 1_000_000) * output_price
  )
  whisper_cost = whisper_minutes * whisper_price
  return gemini_cost + whisper_cost


async def gemini_verify_prices_per_million() -> tuple[float, float]:
  """(input, output) rates of the verify model, without a promo period: admin setting, else environment."""
  input_price = await admin_settings.get_effective("gemini_verify_input_price_per_m", GEMINI_VERIFY_INPUT_PRICE_PER_M)
  output_price = await admin_settings.get_effective("gemini_verify_output_price_per_m", GEMINI_VERIFY_OUTPUT_PRICE_PER_M)
  return input_price, output_price


async def estimate_verify_cost(input_tokens: int, output_tokens: int, thinking_tokens: int = 0) -> float:
  """Cost of the verify step, always computed and shown APART from cost_estimate: its model and rates
  differ."""
  if llm_mode.is_fake():
    return 0.0  # nothing is billed
  input_price, output_price = await gemini_verify_prices_per_million()
  return (
    (input_tokens / 1_000_000) * input_price
    + ((output_tokens + thinking_tokens) / 1_000_000) * output_price
  )


async def estimate_translate_cost(input_tokens: int, output_tokens: int, thinking_tokens: int = 0) -> float:
  """Cost of a translation call: admin setting, else GEMINI_TRANSLATE_*_PRICE_PER_M. Thinking tokens
  are billed as output."""
  if llm_mode.is_fake():
    return 0.0  # nothing is billed
  input_price = await admin_settings.get_effective("gemini_translate_input_price_per_m", GEMINI_TRANSLATE_INPUT_PRICE_PER_M)
  output_price = await admin_settings.get_effective("gemini_translate_output_price_per_m", GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M)
  return (
    (input_tokens / 1_000_000) * input_price
    + ((output_tokens + thinking_tokens) / 1_000_000) * output_price
  )
