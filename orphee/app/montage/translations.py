"""Translation for the montage: subtitles of a transcribed extract, and a content's texts in the
subtitle language.

- cached per (extract, language, model), never translated again on resume;
- the row is saved 'pending' before the call and 'done' on answer;
- the cost is logged (admin only) and counts towards the budget caps; exhausted credit arms the
  billing breaker."""
from typing import Optional

from .. import admin_settings, llm_mode, publication_store, translation_store
from ..config import GEMINI_TRANSLATE_MODEL
from ..services import budget
from ..services.clipper_contents import normalize_hashtags
from ..services.clipper_errors import ClipperError
from ..services.languages import to_whisper_language
from ..services.moment_texts import effective_texts
from ..services.pricing import estimate_translate_cost
from ..services.translate import TranslationResult, translate_texts
from .captions import Phrase, TimedWord, split_phrases

COST_LOG_SOURCE = "translate"


def needs_translation(audio_language: Optional[str], subtitle_language: str) -> bool:
  """Unknown source language: translate anyway, the model identifies it."""
  if not audio_language:
    return True
  return to_whisper_language(audio_language) != to_whisper_language(subtitle_language)


async def _translate_and_log(texts: list[str], source: Optional[str], target: str) -> tuple[TranslationResult, float]:
  await budget.assert_ai_spend_allowed()
  try:
    result = await translate_texts(texts, source, target)
  except ClipperError as e:
    if e.is_payment_exhausted:
      await budget.handle_billing_exhausted(e)
    raise
  cost = await estimate_translate_cost(result.input_tokens, result.output_tokens, result.thinking_tokens)
  await budget.record_cost(COST_LOG_SOURCE, cost)
  return result, cost


async def translated_phrases(
  extract_transcript_id: str, words: list[TimedWord], source: Optional[str], target: str,
) -> list[Phrase]:
  """Translated sentences, keeping the original sentence times."""
  model = llm_mode.model_name(await admin_settings.get_effective("gemini_translate_model", GEMINI_TRANSLATE_MODEL))
  cached = await translation_store.db_get_extract_translation(extract_transcript_id, target, model)
  if cached is not None and cached["status"] == "done":
    return [Phrase(p["text"], float(p["start"]), float(p["end"])) for p in cached["phrases"] or []]

  phrases = split_phrases(words)
  if not phrases:
    return []
  translation_id = await translation_store.db_create_extract_translation_pending(extract_transcript_id, target, model)
  try:
    result, cost = await _translate_and_log([p.text for p in phrases], source, target)
  except ClipperError as e:
    await translation_store.db_fail_extract_translation(translation_id, e.message)
    raise
  translated = [Phrase(text, p.start, p.end) for text, p in zip(result.texts, phrases)]
  await translation_store.db_finish_extract_translation(
    translation_id, [{"text": p.text, "start": p.start, "end": p.end} for p in translated],
    result.input_tokens, result.output_tokens, result.thinking_tokens, cost,
  )
  return translated


_TEXT_FIELDS = ("title", "hook", "description")


async def moment_texts_in(moment: dict, language: Optional[str], edited: bool = True) -> dict:
  """A content's title, hook, description and hashtags in `language` (the original publication language
  if None or equal). `edited` applies the user's edits over the proposal; False returns the proposal
  alone, translated if needed."""
  proposal = await proposed_texts_in(moment, language)
  if not edited:
    return proposal
  edit = await publication_store.get_current(str(moment["id"]), language or "")
  if edit is None:
    return proposal
  return {**proposal, "title": edit["title"] or proposal["title"], "description": edit["description"] or "",
          "hashtags": list(edit["hashtags"] or [])}


async def proposed_texts_in(moment: dict, language: Optional[str]) -> dict:
  """The AI proposal, verify corrections included, translated if the language differs. Never the user's
  edits."""
  texts = effective_texts(moment)
  original = {
    "title": texts["publish_title"] or "", "hook": texts["publish_hook"] or "",
    "description": texts["publish_description"] or "", "hashtags": list(texts["publish_hashtags"]),
  }
  if not language or not needs_translation(moment.get("audio_language_used"), language):
    return original
  cached = await translation_store.db_get_content_translation(str(moment["id"]), language)
  if cached is not None:
    return {field: cached.get(field) or original[field] for field in (*_TEXT_FIELDS, "hashtags")}

  sources = [original[field] for field in _TEXT_FIELDS] + original["hashtags"]
  result, cost = await _translate_and_log(sources, moment.get("audio_language_used"), language)
  translated = {field: result.texts[i] for i, field in enumerate(_TEXT_FIELDS)}
  translated["hashtags"] = normalize_hashtags(result.texts[len(_TEXT_FIELDS):])
  if llm_mode.is_fake():
    return translated   # this cache is not keyed by model: a fake translation is never stored in it
  await translation_store.db_insert_content_translation(
    str(moment["id"]), language, translated, result.model,
    result.input_tokens, result.output_tokens, result.thinking_tokens, cost,
  )
  return translated
