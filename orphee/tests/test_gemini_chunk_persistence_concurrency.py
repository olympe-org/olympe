"""Écritures DB concurrentes depuis plusieurs tranches en parallèle (brief
phase A, résistance, suite, 2026-11-18, point 1, garde-fou 2) : chaque
appel à db_start/finish/fail_gemini_chunk_run ouvre sa PROPRE connexion
(jamais partagée entre coroutines concurrentes) — sûr sans verrou explicite.
Vérifié ici avec une vraie concurrence réelle (CLIPPER_CHUNK_CONCURRENCY=3),
sur une vraie base PostgreSQL."""
import asyncio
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
  username = f"chunk-concurrency-test-{uuid.uuid4().hex[:10]}"
  src_id = str(uuid.uuid4())
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')",
      (user_id, username),
    )
    await conn.execute(
      """
      INSERT INTO orphee_clipper_sources (id, user_id, url, platform, status, requested_start_seconds, requested_end_seconds)
      VALUES (%s, %s, 'https://x', 'youtube', 'analyzing', 0, 60)
      """,
      (src_id, user_id),
    )
    await conn.commit()
  yield src_id
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))  # CASCADE nettoie la source
    await conn.commit()


async def test_concurrent_chunk_start_calls_do_not_cross_contaminate(source_id):
  """3 tranches 'démarrent' en même temps (concurrency=3 réelle) — chacune
  doit obtenir SON PROPRE run_id, sans écraser ni mélanger les bornes des
  autres (la connexion par appel garantit l'isolation)."""
  results = await asyncio.gather(*(
    clipper_store.db_start_gemini_chunk_run(
      source_id, chunk_index=i, attempt=1, chunk_start_seconds=float(i * 100), chunk_end_seconds=float(i * 100 + 90),
      gemini_model="gemini-x", prompt_version="contents-v4", thinking_level="MEDIUM", audio_language="fr",
    )
    for i in range(3)
  ))

  assert len(set(results)) == 3  # 3 run_id distincts

  rows = await clipper_store.db_get_gemini_runs(source_id)
  assert len(rows) == 3
  by_index = {r["chunk_index"]: r for r in rows}
  for i in range(3):
    assert by_index[i]["status"] == "started"
    assert float(by_index[i]["chunk_start_seconds"]) == float(i * 100)
    assert float(by_index[i]["chunk_end_seconds"]) == float(i * 100 + 90)


async def test_concurrent_start_then_finish_or_fail_resolve_independently(source_id):
  """3 tranches démarrent en parallèle, puis se terminent en parallèle (2
  réussissent, 1 échoue) — chaque résolution ne doit affecter QUE sa propre
  ligne."""
  run_ids = await asyncio.gather(*(
    clipper_store.db_start_gemini_chunk_run(
      source_id, chunk_index=i, attempt=1, chunk_start_seconds=float(i * 100), chunk_end_seconds=float(i * 100 + 90),
      gemini_model="gemini-x", prompt_version="contents-v4", thinking_level="MEDIUM", audio_language="fr",
    )
    for i in range(3)
  ))

  await asyncio.gather(
    clipper_store.db_finish_gemini_chunk_run(run_ids[0], "raw-0", [{"x": 0}], 10, 20, 30),
    clipper_store.db_finish_gemini_chunk_run(run_ids[1], "raw-1", [{"x": 1}], 11, 21, 31),
    clipper_store.db_fail_gemini_chunk_run(run_ids[2], "panne réseau simulée"),
  )

  done_chunks = await clipper_store.db_get_done_gemini_chunks(source_id)
  assert set(done_chunks.keys()) == {0, 1}
  assert done_chunks[0]["raw_text"] == "raw-0"
  assert done_chunks[0]["input_tokens"] == 10
  assert done_chunks[1]["raw_text"] == "raw-1"

  rows = await clipper_store.db_get_gemini_runs(source_id)
  failed_row = next(r for r in rows if r["chunk_index"] == 2)
  assert failed_row["status"] == "failed"
  assert failed_row["error"] == "panne réseau simulée"
  # Jamais confondue avec une réussite (brief point 1 — "marquée peut-être
  # facturée") : pas dans db_get_done_gemini_chunks.
  assert 2 not in done_chunks
