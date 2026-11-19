"""Tests d'intégration PostgreSQL RÉELLE pour job_store.db_get_active_job_for_user
(brief, tâche 6, 2026-11-18) — source de vérité DB pour "un job actif
existe déjà", nécessaire dès qu'un job peut être exécuté par un PROCESS
différent de celui qui répond à la requête HTTP (téléchargement sur la
file)."""
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app import job_store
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
async def user_id(real_db):
  uid = str(uuid.uuid4())
  username = f"active-job-test-{uuid.uuid4().hex[:10]}"
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')", (uid, username),
    )
    await conn.commit()
  yield uid
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (uid,))  # CASCADE nettoie orphee_jobs
    await conn.commit()


async def _insert_job(user_id: str, status: str) -> str:
  job_id = str(uuid.uuid4())
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_jobs (id, user_id, title, status) VALUES (%s, %s, 'x', %s)",
      (job_id, user_id, status),
    )
    await conn.commit()
  return job_id


async def test_no_active_job_returns_none(user_id):
  assert await job_store.db_get_active_job_for_user(user_id) is None


async def test_pending_job_is_active(user_id):
  job_id = await _insert_job(user_id, "pending")

  active = await job_store.db_get_active_job_for_user(user_id)

  assert active == {"job_id": job_id, "status": "pending"}


async def test_downloading_and_processing_are_also_active(user_id):
  for status in ("downloading", "processing"):
    job_id = await _insert_job(user_id, status)
    active = await job_store.db_get_active_job_for_user(user_id)
    assert active["job_id"] == job_id
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
      await conn.execute("DELETE FROM orphee_jobs WHERE id = %s", (job_id,))
      await conn.commit()


async def test_done_failed_and_cancelled_jobs_are_never_active(user_id):
  for status in ("done", "failed", "cancelled"):
    await _insert_job(user_id, status)

  assert await job_store.db_get_active_job_for_user(user_id) is None


async def test_a_worker_run_job_stuck_pending_in_memory_is_still_correctly_seen_as_active_from_db(user_id):
  """Le bug que ce correctif évite (brief, tâche 6) : un job dont la
  progression est tenue par un AUTRE process (worker) reste visible comme
  actif via la DB, même si job_store._jobs (en mémoire, PAR PROCESS) ne
  l'a jamais vu changer de statut."""
  job_id = await _insert_job(user_id, "downloading")
  assert job_store.get_job(job_id) is None  # jamais créé dans CE process-ci

  active = await job_store.db_get_active_job_for_user(user_id)

  assert active == {"job_id": job_id, "status": "downloading"}
