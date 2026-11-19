"""Historique par tentative (brief phase A, résistance, suite, 2026-11-18,
point 2) : step_start puis step_done/failed pour LA MÊME tentative doivent
mettre à jour la MÊME ligne (jamais deux), une tentative différente crée
une nouvelle ligne — visible admin, jamais écrasé contrairement à `steps`."""
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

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
async def source_id(real_db):
  user_id = str(uuid.uuid4())
  username = f"step-history-test-{uuid.uuid4().hex[:10]}"
  src_id = str(uuid.uuid4())
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')",
      (user_id, username),
    )
    await conn.execute(
      """
      INSERT INTO orphee_clipper_sources (id, user_id, url, platform, status, steps, current_attempt)
      VALUES (%s, %s, 'https://x', 'youtube', 'analyzing', '{}'::jsonb, 1)
      """,
      (src_id, user_id),
    )
    await conn.commit()
  yield src_id
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))
    await conn.commit()


async def test_step_start_then_done_update_the_same_row_for_one_attempt(source_id):
  clipper_store._sources.clear()
  await clipper_store.ensure_source_in_memory(source_id)

  await clipper_store.step_start(source_id, "download")
  await clipper_store.step_done(source_id, "download", message="ok")

  history = await clipper_store.db_get_step_history(source_id)
  assert len(history) == 1
  assert history[0]["attempt"] == 1
  assert history[0]["status"] == "done"
  assert history[0]["message"] == "ok"


async def test_different_attempts_create_separate_history_rows(source_id):
  clipper_store._sources.clear()
  await clipper_store.ensure_source_in_memory(source_id)

  await clipper_store.step_start(source_id, "download")
  await clipper_store.step_failed(source_id, "download", "SOURCE_FILE_CORRUPT", "boom")

  # Nouvelle tentative : current_attempt posé à 2 (comme run_analysis le
  # ferait en tête de fonction), même étape rejouée.
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_clipper_sources SET current_attempt = 2 WHERE id = %s", (source_id,))
    await conn.commit()
  clipper_store._sources.clear()
  await clipper_store.ensure_source_in_memory(source_id)

  await clipper_store.step_start(source_id, "download")
  await clipper_store.step_done(source_id, "download")

  history = await clipper_store.db_get_step_history(source_id)
  assert len(history) == 2
  by_attempt = {h["attempt"]: h for h in history}
  assert by_attempt[1]["status"] == "failed"
  assert by_attempt[1]["error_code"] == "SOURCE_FILE_CORRUPT"
  assert by_attempt[2]["status"] == "done"
