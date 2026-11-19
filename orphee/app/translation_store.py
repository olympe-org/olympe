"""Persistance des traductions (migration 76) : sous-titres par extrait
transcrit (orphee_clipper_extract_translations) et textes d'un contenu
(orphee_clipper_translations). Jamais d'écrasement : une traduction faite
n'est jamais refaite (clé de cache), seule une ligne 'pending'/'failed'
peut être reprise."""
from typing import Optional

from psycopg.types.json import Jsonb

from .pg import fetch_one as _fetch_one


async def db_get_extract_translation(extract_transcript_id: str, language: str, model: str) -> Optional[dict]:
  return await _fetch_one(
    "SELECT * FROM orphee_clipper_extract_translations WHERE extract_transcript_id = %s AND language = %s AND model = %s",
    (extract_transcript_id, language, model),
  )


async def db_create_extract_translation_pending(extract_transcript_id: str, language: str, model: str) -> str:
  """Posée AVANT l'appel au modèle ; idempotente sur la clé de cache."""
  row = await _fetch_one(
    """
    INSERT INTO orphee_clipper_extract_translations (extract_transcript_id, language, model, status)
    VALUES (%s, %s, %s, 'pending')
    ON CONFLICT (extract_transcript_id, language, model)
    DO UPDATE SET status = orphee_clipper_extract_translations.status
    RETURNING id
    """,
    (extract_transcript_id, language, model),
  )
  return str(row["id"])


async def db_finish_extract_translation(
  translation_id: str, phrases: list[dict], input_tokens: int, output_tokens: int, thinking_tokens: int, cost: float,
) -> None:
  await _fetch_one(
    """
    UPDATE orphee_clipper_extract_translations SET status = 'done', phrases = %s, input_tokens = %s,
      output_tokens = %s, thinking_tokens = %s, cost_estimate = %s, error = NULL, finished_at = now()
    WHERE id = %s RETURNING id
    """,
    (Jsonb(phrases), input_tokens, output_tokens, thinking_tokens, cost, translation_id),
  )


async def db_fail_extract_translation(translation_id: str, error: str) -> None:
  await _fetch_one(
    "UPDATE orphee_clipper_extract_translations SET status = 'failed', error = %s, finished_at = now() WHERE id = %s RETURNING id",
    (error, translation_id),
  )


async def db_get_content_translation(content_id: str, language: str) -> Optional[dict]:
  return await _fetch_one(
    "SELECT * FROM orphee_clipper_translations WHERE content_id = %s AND language = %s", (content_id, language),
  )


async def db_insert_content_translation(
  content_id: str, language: str, texts: dict, model: str, input_tokens: int, output_tokens: int,
  thinking_tokens: int, cost: float,
) -> None:
  """Première traduction gagnante : jamais d'écrasement d'une traduction
  existante (éventuellement corrigée à la main, colonne `edited`)."""
  await _fetch_one(
    """
    INSERT INTO orphee_clipper_translations
      (content_id, language, title, hook, description, hashtags, model, input_tokens, output_tokens,
       thinking_tokens, cost_estimate)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (content_id, language) DO NOTHING
    RETURNING id
    """,
    (content_id, language, texts.get("title"), texts.get("hook"), texts.get("description"),
     texts.get("hashtags") or [], model, input_tokens, output_tokens, thinking_tokens, cost),
  )
