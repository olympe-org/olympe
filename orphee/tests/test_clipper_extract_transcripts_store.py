"""Tests d'intégration PostgreSQL RÉELLE pour les fonctions clipper_store.py
du cache de transcription par extrait (brief phase C, tâche 5, 2026-11-18)."""
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import clipper_store
from app.config import DATABASE_URL

pytestmark = pytest.mark.asyncio


async def _db_available() -> bool:
  try:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, connect_timeout=2):
      return True
  except Exception:
    return False


@pytest.fixture
async def real_db():
  if not await _db_available():
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL — test d'intégration.")


@pytest.fixture
async def moment(real_db):
  """Un utilisateur + une source (avec fichiers locaux factices) + un moment
  — nettoyés en cascade (ON DELETE CASCADE depuis orphee_users)."""
  user_id = str(uuid.uuid4())
  username = f"extract-transcript-test-{uuid.uuid4().hex[:10]}"
  source_id = str(uuid.uuid4())
  moment_id = str(uuid.uuid4())
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')", (user_id, username),
    )
    await conn.execute(
      """
      INSERT INTO orphee_clipper_sources
        (id, user_id, url, platform, status, requested_start_seconds, audio_language_used,
         raw_path, lowres_path, audio_path)
      VALUES (%s, %s, 'https://x', 'youtube', 'analyzed', 100.0, 'fr', '/x/raw.mp4', '/x/lowres.mp4', '/x/audio.mp3')
      """,
      (source_id, user_id),
    )
    await conn.execute(
      """
      INSERT INTO orphee_clipper_moments
        (id, source_id, category, display_title, publish_title, segments)
      VALUES (%s, %s, 'funny', 't', 't', %s)
      """,
      (moment_id, source_id, Jsonb([{"start": 120.0, "end": 135.0, "start_visual": "2:00", "end_visual": "2:15"}])),
    )
    await conn.commit()
  yield {"user_id": user_id, "source_id": source_id, "moment_id": moment_id}
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))
    await conn.commit()


# ── db_get_moment_for_transcription ──────────────────────────────────────────

async def test_get_moment_for_transcription_returns_bounds_and_source_files(moment):
  row = await clipper_store.db_get_moment_for_transcription(moment["moment_id"])

  assert row is not None
  assert float(row["start_seconds"]) == 120.0
  assert float(row["end_seconds"]) == 135.0
  assert float(row["requested_start_seconds"]) == 100.0
  assert row["audio_language_used"] == "fr"
  assert row["audio_path"] == "/x/audio.mp3"
  assert row["purged_at"] is None


async def test_get_moment_for_transcription_returns_none_when_absent():
  assert await clipper_store.db_get_moment_for_transcription(str(uuid.uuid4())) is None


# ── Cache exact (moment, plage, langue, modèle) ─────────────────────────────

async def test_get_extract_transcript_returns_none_before_any_write(moment):
  row = await clipper_store.db_get_extract_transcript(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  assert row is None


async def test_create_pending_then_finish_round_trip(moment):
  record_id = await clipper_store.db_create_extract_transcript_pending(
    moment["moment_id"], 120.0, 135.0, None, "whisper-1",
  )
  pending = await clipper_store.db_get_extract_transcript(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  assert pending["status"] == "pending"

  words = [{"word": "salut", "start": 121.0, "end": 121.4}]
  await clipper_store.db_finish_extract_transcript(record_id, words, 0.25, 0.0025)

  done = await clipper_store.db_get_extract_transcript(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  assert done["status"] == "done"
  assert done["words"] == words
  assert float(done["minutes_transcribed"]) == pytest.approx(0.25)
  assert float(done["cost_estimate"]) == pytest.approx(0.0025)
  assert done["finished_at"] is not None


async def test_create_pending_is_idempotent_on_the_same_cache_key(moment):
  """Une reprise (échec transitoire relancé) qui retombe sur EXACTEMENT la
  même config (moment, plage, langue, modèle) doit réutiliser la MÊME
  ligne — jamais en créer une deuxième (brief phase C, tâche 5)."""
  id1 = await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  id2 = await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, None, "whisper-1")

  assert id1 == id2
  rows = await clipper_store.db_get_extract_transcripts_for_source(moment["source_id"])
  assert len(rows) == 1


async def test_null_subtitle_language_is_treated_as_a_single_cache_value(moment):
  """Bug potentiel corrigé par la migration (COALESCE) : deux lignes
  subtitle_language=NULL pour la même (moment, plage, modèle) NE DOIVENT
  PAS pouvoir coexister — PostgreSQL traiterait sinon deux NULL comme
  jamais en conflit sur un index unique classique."""
  await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, None, "whisper-1")

  rows = await clipper_store.db_get_extract_transcripts_for_source(moment["source_id"])
  assert len(rows) == 1


async def test_different_subtitle_language_is_a_different_cache_entry(moment):
  await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, "en", "whisper-1")

  rows = await clipper_store.db_get_extract_transcripts_for_source(moment["source_id"])
  assert len(rows) == 2


async def test_different_range_on_the_same_moment_is_a_different_cache_entry(moment):
  await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  await clipper_store.db_create_extract_transcript_pending(moment["moment_id"], 118.0, 140.0, None, "whisper-1")

  rows = await clipper_store.db_get_extract_transcripts_for_source(moment["source_id"])
  assert len(rows) == 2


# ── Échec ────────────────────────────────────────────────────────────────────

async def test_fail_extract_transcript_persists_error_and_code(moment):
  record_id = await clipper_store.db_create_extract_transcript_pending(
    moment["moment_id"], 120.0, 135.0, None, "whisper-1",
  )

  await clipper_store.db_fail_extract_transcript(record_id, "Erreur IA.", "AI_UNAVAILABLE")

  row = await clipper_store.db_get_extract_transcript(moment["moment_id"], 120.0, 135.0, None, "whisper-1")
  assert row["status"] == "failed"
  assert row["error"] == "Erreur IA."
  assert row["error_code"] == "AI_UNAVAILABLE"


# ── Vue admin (coûts inclus) ─────────────────────────────────────────────────

async def test_list_extract_transcripts_for_source_includes_cost(moment):
  record_id = await clipper_store.db_create_extract_transcript_pending(
    moment["moment_id"], 120.0, 135.0, None, "whisper-1",
  )
  await clipper_store.db_finish_extract_transcript(record_id, [], 0.25, 0.0025)

  rows = await clipper_store.db_get_extract_transcripts_for_source(moment["source_id"])

  assert len(rows) == 1
  assert float(rows[0]["cost_estimate"]) == pytest.approx(0.0025)


async def test_list_extract_transcripts_for_source_is_empty_for_unrelated_source():
  rows = await clipper_store.db_get_extract_transcripts_for_source(str(uuid.uuid4()))
  assert rows == []
