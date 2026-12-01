import asyncio
import time
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app import task_queue, worker
from app.config import DATABASE_URL

pytestmark = pytest.mark.asyncio

FAKE_TASK_TYPE = "fake_long_gemini_call"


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
  username = f"grace-period-test-{uuid.uuid4().hex[:10]}"
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')",
      (uid, username),
    )
    await conn.commit()
  yield uid
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (uid,))
    await conn.commit()


@pytest.fixture(autouse=True)
def short_grace_period(monkeypatch):
  monkeypatch.setattr(worker, "WORKER_SHUTDOWN_GRACE_SECONDS", 0.3)
  yield
  worker._shutdown.clear()


@pytest.fixture
def fake_long_gemini_handler(monkeypatch):
  call_log = {"started": False, "thread_finished": False}

  def blocking_gemini_call():
    call_log["started"] = True
    time.sleep(2.0)
    call_log["thread_finished"] = True

  async def handler(task, lease):
    await asyncio.to_thread(blocking_gemini_call)

  monkeypatch.setitem(worker.TASK_HANDLERS, FAKE_TASK_TYPE, handler)
  return call_log


async def test_grace_period_exceeded_releases_lease_promptly_and_lets_another_worker_resume(
  user_id, fake_long_gemini_handler,
):
  task_id = await task_queue.enqueue_task(FAKE_TASK_TYPE, "test-grace", user_id, {})
  claimed = await task_queue.claim_next_task("test-grace", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5)
  assert str(claimed["id"]) == task_id

  worker._shutdown.set()

  start = time.monotonic()
  await worker._execute_task(claimed)
  elapsed = time.monotonic() - start

  assert elapsed < 1.5, f"le worker a attendu {elapsed:.2f}s — il ne devait pas dépasser la grâce + marge"
  assert fake_long_gemini_handler["started"] is True
  assert fake_long_gemini_handler["thread_finished"] is False

  row = await task_queue.get_task(task_id)
  assert row["status"] == "queued"
  assert row["locked_by"] is None

  reclaimed = await task_queue.claim_next_task("test-grace", "worker-b", lease_seconds=60, max_concurrent_per_user=5)
  assert reclaimed is not None
  assert str(reclaimed["id"]) == task_id
  assert reclaimed["lease_token"] == claimed["lease_token"] + 1


async def test_late_write_from_orphaned_thread_is_rejected_by_lease_fencing(user_id):
  from app import clipper_store

  await task_queue.enqueue_task("clipper_analysis", "test-grace-fencing", user_id, {})
  claimed_a = await task_queue.claim_next_task("test-grace-fencing", "worker-a", lease_seconds=60, max_concurrent_per_user=5)
  lease_a = task_queue.TaskLease(str(claimed_a["id"]), "worker-a", claimed_a["lease_token"])

  src_id = str(uuid.uuid4())
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_clipper_sources (id, user_id, url, platform, status) VALUES (%s, %s, 'https://x', 'youtube', 'analyzing')",
      (src_id, user_id),
    )
    await conn.commit()
  run_id = await clipper_store.db_start_gemini_chunk_run(
    src_id, 0, 1, 0.0, 600.0, "gemini-x", "contents-v4", "MEDIUM", "fr",
  )

  await task_queue.release_task(lease_a)
  await task_queue.claim_next_task("test-grace-fencing", "worker-b", lease_seconds=60, max_concurrent_per_user=5)

  ok = await clipper_store.db_finish_gemini_chunk_run(
    run_id, "raw tardif", [{"x": 1}], 10, 20, 30,
    task_id=lease_a.task_id, worker_id=lease_a.worker_id, lease_token=lease_a.lease_token,
  )

  assert ok is False
  row = await clipper_store.db_get_gemini_runs(src_id)
  assert row[0]["status"] == "started"


FAKE_CONTENTION_TASK_TYPE = "fake_resource_contention"


@pytest.fixture
def fake_contention_handler(monkeypatch):
  async def handler(task, lease):
    raise task_queue.TaskRequeueWithoutAttempt("créneau de ressource plein", retry_delay_seconds=0.01)

  monkeypatch.setitem(worker.TASK_HANDLERS, FAKE_CONTENTION_TASK_TYPE, handler)


async def test_resource_contention_requeues_without_failing_or_consuming_an_attempt(
  user_id, fake_contention_handler,
):
  task_id = await task_queue.enqueue_task(FAKE_CONTENTION_TASK_TYPE, "test-contention", user_id, {})
  claimed = await task_queue.claim_next_task("test-contention", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5)
  assert claimed["attempt"] == 1

  await worker._execute_task(claimed)

  row = await task_queue.get_task(task_id)
  assert row["status"] == "queued"
  assert row["locked_by"] is None
  assert row["attempt"] == 0
  assert row["error"] is None
