"""Traduction de textes courts (phrases de sous-titres, titres) via Gemini
— modèle isolé derrière GEMINI_TRANSLATE_MODEL (réglage admin
`gemini_translate_model`), par lots de TRANSLATE_BATCH_SIZE.

Ce module ne fait QUE l'appel au modèle : cache, persistance, coûts et
plafonds sont gérés par l'appelant (montage/translations.py)."""
import asyncio
import json
from dataclasses import dataclass

from google import genai
from google.genai import types

from .. import admin_settings
from ..config import GEMINI_API_KEY, GEMINI_CALL_TIMEOUT_SECONDS, GEMINI_TRANSLATE_MODEL, TRANSLATE_BATCH_SIZE
from .clipper_errors import ClipperError, map_ai_error
from .languages import language_label

_PROVIDER = "Gemini (traduction)"
_RESPONSE_SCHEMA = types.Schema(type=types.Type.ARRAY, items=types.Schema(type=types.Type.STRING))
_ATTEMPTS_PER_BATCH = 2  # 1 essai + 1 retry si la réponse n'a pas le bon nombre d'éléments


@dataclass(frozen=True)
class TranslationResult:
  texts: list[str]
  model: str
  input_tokens: int
  output_tokens: int
  thinking_tokens: int


def build_prompt(texts: list[str], source_language: str | None, target_language: str) -> str:
  source = language_label(source_language) if source_language else "la langue d'origine"
  return (
    f"Traduis chacun des {len(texts)} éléments de la liste JSON ci-dessous de {source} vers "
    f"{language_label(target_language)}. Ce sont des sous-titres ou des titres de vidéo : traduction "
    "naturelle et orale, même ton, phrases courtes, pas d'explication. Renvoie UNIQUEMENT un tableau "
    f"JSON de exactement {len(texts)} chaînes, dans le même ordre.\n\n" + json.dumps(texts, ensure_ascii=False)
  )


def parse_response(raw_text: str, expected: int) -> list[str] | None:
  try:
    data = json.loads(raw_text)
  except (json.JSONDecodeError, TypeError):
    return None
  if not isinstance(data, list) or len(data) != expected:
    return None
  return [str(item).strip() for item in data]


def _generate(prompt: str, expected: int, model: str) -> tuple[list[str] | None, int, int, int]:
  client = genai.Client(api_key=GEMINI_API_KEY)
  config = types.GenerateContentConfig(response_mime_type="application/json", response_schema=_RESPONSE_SCHEMA)
  tokens = [0, 0, 0]
  for _ in range(_ATTEMPTS_PER_BATCH):
    response = client.models.generate_content(model=model, contents=[prompt], config=config)
    usage = getattr(response, "usage_metadata", None)
    tokens[0] += getattr(usage, "prompt_token_count", 0) or 0
    tokens[1] += getattr(usage, "candidates_token_count", 0) or 0
    tokens[2] += getattr(usage, "thoughts_token_count", 0) or 0
    texts = parse_response(response.text, expected)
    if texts is not None:
      return texts, *tokens
  return None, *tokens


async def translate_texts(texts: list[str], source_language: str | None, target_language: str) -> TranslationResult:
  model = await admin_settings.get_effective("gemini_translate_model", GEMINI_TRANSLATE_MODEL)
  if not GEMINI_API_KEY or not model:
    raise ClipperError("AI_UNAVAILABLE", "Traduction indisponible : GEMINI_API_KEY ou GEMINI_TRANSLATE_MODEL non configuré.")
  translated: list[str] = []
  totals = [0, 0, 0]
  for offset in range(0, len(texts), TRANSLATE_BATCH_SIZE):
    batch = texts[offset: offset + TRANSLATE_BATCH_SIZE]
    try:
      result, *tokens = await asyncio.wait_for(
        asyncio.to_thread(_generate, build_prompt(batch, source_language, target_language), len(batch), model),
        timeout=GEMINI_CALL_TIMEOUT_SECONDS,
      )
    except genai.errors.APIError as e:
      raise map_ai_error(str(e), _PROVIDER)
    except asyncio.TimeoutError:
      raise ClipperError("AI_UNAVAILABLE", f"{_PROVIDER} n'a pas répondu dans le délai ({GEMINI_CALL_TIMEOUT_SECONDS}s).")
    totals = [a + b for a, b in zip(totals, tokens)]
    if result is None:
      raise ClipperError("AI_UNAVAILABLE", "La traduction n'a pas renvoyé un format de réponse valide.")
    translated += result
  return TranslationResult(translated, model, *totals)
