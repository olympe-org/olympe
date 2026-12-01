import asyncio
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app import job_store, task_queue, worker
from app.config import DATABASE_URL

pytestmark = pytest.mark.asyncio

FAKE_TASK_TYPE = "fake_cancellable_task"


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
  username = f"cancel-test-{uuid.uuid4().hex[:10]}"
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')", (uid, username))
    await conn.commit()
  yield uid
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (uid,))
    await conn.commit()


@pytest.fixture(autouse=True)
def fast_heartbeat(monkeypatch):
  monkeypatch.setattr(worker, "WORKER_HEARTBEAT_SECONDS", 0.1)


@pytest.fixture
def fake_cancellable_handler(monkeypatch):
  call_log = {"started": False, "cancelled_error_seen": False}

  async def handler(task, lease):
    call_log["started"] = True
    try:
      await asyncio.sleep(5.0)
    except asyncio.CancelledError:
      call_log["cancelled_error_seen"] = True
      raise

  monkeypatch.setitem(worker.TASK_HANDLERS, FAKE_TASK_TYPE, handler)
  return call_log


@pytest.fixture
def fake_cancel_hook(monkeypatch):
  calls = []

  async def hook(task):
    calls.append(str(task["id"]))

  monkeypatch.setitem(worker.TASK_CANCEL_HOOKS, FAKE_TASK_TYPE, hook)
  return calls


async def test_cancel_requested_detected_via_heartbeat_stops_the_task(
  user_id, fake_cancellable_handler, fake_cancel_hook,
):
  task_id = await task_queue.enqueue_task(FAKE_TASK_TYPE, "test-cancel", user_id, {})
  claimed = await task_queue.claim_next_task("test-cancel", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5)
  assert str(claimed["id"]) == task_id

  execute = asyncio.create_task(worker._execute_task(claimed))
  await asyncio.sleep(0.05)
  ok = await task_queue.cancel_task(task_id)
  assert ok is True

  await asyncio.wait_for(execute, timeout=5.0)

  assert fake_cancellable_handler["started"] is True
  assert fake_cancellable_handler["cancelled_error_seen"] is True
  assert fake_cancel_hook == [task_id]

  row = await task_queue.get_task(task_id)
  assert row["status"] == "cancelled"
  assert row["finished_at"] is not None


async def test_cancelled_task_is_never_reclaimed(user_id, fake_cancellable_handler, fake_cancel_hook):
  task_id = await task_queue.enqueue_task(FAKE_TASK_TYPE, "test-cancel-reclaim", user_id, {})
  claimed = await task_queue.claim_next_task(
    "test-cancel-reclaim", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5,
  )
  execute = asyncio.create_task(worker._execute_task(claimed))
  await asyncio.sleep(0.05)
  await task_queue.cancel_task(task_id)
  await asyncio.wait_for(execute, timeout=5.0)

  reclaimed = await task_queue.claim_next_task(
    "test-cancel-reclaim", "worker-b", lease_seconds=60, max_concurrent_per_user=5,
  )
  assert reclaimed is None


async def test_cancel_kills_the_registered_subprocess(user_id, fake_cancel_hook, monkeypatch):
  terminated = []

  class _FakeProcess:
    def terminate(self):
      terminated.append(1)

  related_entity_id = str(uuid.uuid4())

  async def handler(task, lease):
    job_store.register_process(str(task["related_entity_id"]), _FakeProcess())
    await asyncio.sleep(5.0)

  monkeypatch.setitem(worker.TASK_HANDLERS, FAKE_TASK_TYPE, handler)

  task_id = await task_queue.enqueue_task(
    FAKE_TASK_TYPE, "test-cancel-subprocess", user_id, {},
    related_entity_type="x", related_entity_id=related_entity_id,
  )
  claimed = await task_queue.claim_next_task(
    "test-cancel-subprocess", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5,
  )
  execute = asyncio.create_task(worker._execute_task(claimed))
  await asyncio.sleep(0.05)
  await task_queue.cancel_task(task_id)
  await asyncio.wait_for(execute, timeout=5.0)

  assert terminated == [1]


async def test_a_task_cancelled_while_still_queued_is_never_started(
  user_id, fake_cancellable_handler, fake_cancel_hook,
):
  task_id = await task_queue.enqueue_task(FAKE_TASK_TYPE, "test-cancel-queued", user_id, {})

  ok = await task_queue.cancel_task(task_id)
  assert ok is True

  claimed = await task_queue.claim_next_task(
    "test-cancel-queued", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5,
  )
  assert str(claimed["id"]) == task_id
  assert claimed["cancel_requested"] is True

  await worker._execute_task(claimed)

  assert fake_cancellable_handler["started"] is False
  assert fake_cancel_hook == [task_id]
  row = await task_queue.get_task(task_id)
  assert row["status"] == "cancelled"


async def test_cancel_hook_failure_does_not_crash_the_worker(user_id, fake_cancellable_handler, monkeypatch):
  async def failing_hook(task):
    raise RuntimeError("nettoyage cassé")
  monkeypatch.setitem(worker.TASK_CANCEL_HOOKS, FAKE_TASK_TYPE, failing_hook)

  task_id = await task_queue.enqueue_task(FAKE_TASK_TYPE, "test-cancel-hookfail", user_id, {})
  claimed = await task_queue.claim_next_task(
    "test-cancel-hookfail", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5,
  )
  execute = asyncio.create_task(worker._execute_task(claimed))
  await asyncio.sleep(0.05)
  await task_queue.cancel_task(task_id)

  await asyncio.wait_for(execute, timeout=5.0)

  row = await task_queue.get_task(task_id)
  assert row["status"] == "cancelled"


async def test_no_cancel_hook_for_a_task_type_is_not_an_error(user_id, monkeypatch):
  async def handler(task, lease):
    await asyncio.sleep(5.0)
  monkeypatch.setitem(worker.TASK_HANDLERS, FAKE_TASK_TYPE, handler)
  monkeypatch.delitem(worker.TASK_CANCEL_HOOKS, FAKE_TASK_TYPE, raising=False)

  task_id = await task_queue.enqueue_task(FAKE_TASK_TYPE, "test-cancel-nohook", user_id, {})
  claimed = await task_queue.claim_next_task(
    "test-cancel-nohook", worker.WORKER_ID, lease_seconds=60, max_concurrent_per_user=5,
  )
  execute = asyncio.create_task(worker._execute_task(claimed))
  await asyncio.sleep(0.05)
  await task_queue.cancel_task(task_id)

  await asyncio.wait_for(execute, timeout=5.0)

  row = await task_queue.get_task(task_id)
  assert row["status"] == "cancelled"
