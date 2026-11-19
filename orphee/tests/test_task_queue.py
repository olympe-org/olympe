"""Tests d'intégration PostgreSQL RÉELLE pour task_queue.py (brief phase A,
point 14 — "tests unitaires sur la logique coeur, PLUS des tests
d'intégration PostgreSQL réelle pour la concurrence de la file et les
scénarios de mort de worker").

Contrairement au reste de la suite (DB toujours mockée), ces tests ont
BESOIN d'une vraie instance PostgreSQL : le mécanisme testé (FOR UPDATE SKIP
LOCKED, fencing par lease_token, pg_advisory_lock) n'a de sens qu'avec de
vraies transactions concurrentes. S'exécutent dans le conteneur `orphee`
(DATABASE_URL y pointe vers athena réel) ; `pytest.skip` proprement si
indisponible, pour ne jamais casser le reste de la suite ailleurs."""
import asyncio
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app import task_queue
from app.config import DATABASE_URL

pytestmark = pytest.mark.asyncio

TEST_QUEUE_PREFIX = "test-queue-"


async def _db_available() -> bool:
  try:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, connect_timeout=2):
      return True
  except Exception:
    return False


@pytest.fixture
async def real_db():
  if not await _db_available():
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL — tests d'intégration, voir brief phase A.")


@pytest.fixture
async def make_user(real_db):
  """Fabrique N utilisateurs de test, nettoyés en fin de test — supprimer
  l'utilisateur suffit : orphee_tasks.user_id est ON DELETE CASCADE."""
  created = []

  async def _make() -> str:
    user_id = str(uuid.uuid4())
    username = f"task-queue-test-{uuid.uuid4().hex[:10]}"
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
      await conn.execute(
        "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')",
        (user_id, username),
      )
      await conn.commit()
    created.append(user_id)
    return user_id

  yield _make

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    for user_id in created:
      await conn.execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))
    await conn.commit()


@pytest.fixture
def queue_name():
  return f"{TEST_QUEUE_PREFIX}{uuid.uuid4().hex[:8]}"


async def _enqueue(user_id: str, queue: str, **kw) -> str:
  return await task_queue.enqueue_task("dummy_task", queue, user_id, {"n": 1}, **kw)


# ── TaskBusinessFailure (brief phase A, résistance, 2026-11-18) — pur
# Python, aucune DB : un échec métier doit porter son error_kind jusqu'au
# worker, sans dépendre d'une valeur par défaut magique côté appelant. ────

async def test_task_business_failure_defaults_to_transient():
  err = task_queue.TaskBusinessFailure("boom")
  assert err.error_kind == task_queue.TRANSIENT
  assert str(err) == "boom"


async def test_task_business_failure_carries_explicit_error_kind():
  err = task_queue.TaskBusinessFailure("vidéo privée", error_kind=task_queue.PERMANENT)
  assert err.error_kind == task_queue.PERMANENT


# ── Claim / SKIP LOCKED ──────────────────────────────────────────────────────

async def test_claim_returns_none_on_empty_queue(make_user, queue_name):
  task = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  assert task is None


async def test_claim_increments_lease_token_from_zero(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)

  task = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  assert str(task["id"]) == task_id
  assert task["lease_token"] == 1
  assert task["status"] == "leased"
  assert task["attempt"] == 1


async def test_claim_is_exclusive_a_second_worker_gets_nothing(make_user, queue_name):
  """FOR UPDATE SKIP LOCKED : une seule tâche, un seul claim réussit."""
  user_id = await make_user()
  await _enqueue(user_id, queue_name)

  first = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  second = await task_queue.claim_next_task(queue_name, "worker-b", lease_seconds=30, max_concurrent_per_user=5)

  assert first is not None
  assert second is None


# ── Fencing : empêche toute double exécution effective (brief phase A, point 1) ─

async def test_stale_worker_cannot_complete_after_another_worker_reclaimed(make_user, queue_name):
  """Le scénario critique : un worker A dont le bail a expiré (heartbeat
  bloqué/mort) ne doit JAMAIS pouvoir écrire un succès après qu'un worker B
  a repris la même tâche — même si A finit par se réveiller et tente
  quand même d'écrire."""
  user_id = await make_user()
  await _enqueue(user_id, queue_name)

  claimed_a = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease_a = task_queue.TaskLease(str(claimed_a["id"]), "worker-a", claimed_a["lease_token"])

  # Worker A "meurt" : on simule le reaper le reprenant (bail expiré) en
  # remettant la tâche en file nous-mêmes, comme reap_stalled_tasks le ferait.
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_tasks SET status='queued', locked_by=NULL, leased_until=NULL WHERE id=%s",
      (lease_a.task_id,),
    )
    await conn.commit()

  claimed_b = await task_queue.claim_next_task(queue_name, "worker-b", lease_seconds=30, max_concurrent_per_user=5)
  assert claimed_b is not None
  assert claimed_b["lease_token"] == 2  # incrémenté à la reprise

  # Worker A, périmé, tente quand même de terminer "en succès" — doit échouer.
  stale_complete_ok = await task_queue.complete_task(lease_a, result={"from": "stale-worker-a"})
  assert stale_complete_ok is False

  # Worker B, légitime, peut terminer normalement.
  lease_b = task_queue.TaskLease(str(claimed_b["id"]), "worker-b", claimed_b["lease_token"])
  ok = await task_queue.complete_task(lease_b, result={"from": "worker-b"})
  assert ok is True

  final = await task_queue.get_task(lease_a.task_id)
  assert final["status"] == "done"
  assert final["result"] == {"from": "worker-b"}  # jamais écrasé par A


async def test_heartbeat_sync_rejected_once_fencing_lost(make_user, queue_name):
  user_id = await make_user()
  await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  ok_before = task_queue._heartbeat_sync(lease, 30)
  assert ok_before is True

  # Un autre worker reprend la tâche (nouveau lease_token) -> l'ancien jeton
  # ne doit plus matcher.
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_tasks SET lease_token = lease_token + 1, locked_by='worker-b' WHERE id=%s",
      (lease.task_id,),
    )
    await conn.commit()

  ok_after = task_queue._heartbeat_sync(lease, 30)
  assert ok_after is False


# ── Annulation réelle (brief, suite tâche 6, 2026-11-18) ────────────────────

async def test_heartbeat_sync_with_cancel_check_reports_false_by_default(make_user, queue_name):
  user_id = await make_user()
  await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  ok, cancel_requested = task_queue._heartbeat_sync_with_cancel_check(lease, 30)

  assert ok is True
  assert cancel_requested is False


async def test_heartbeat_sync_with_cancel_check_sees_a_pending_cancellation(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  await task_queue.cancel_task(task_id)

  ok, cancel_requested = task_queue._heartbeat_sync_with_cancel_check(lease, 30)

  assert ok is True
  assert cancel_requested is True


async def test_heartbeat_sync_with_cancel_check_rejected_once_fencing_lost(make_user, queue_name):
  user_id = await make_user()
  await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_tasks SET lease_token = lease_token + 1, locked_by='worker-b' WHERE id=%s", (lease.task_id,),
    )
    await conn.commit()

  ok, cancel_requested = task_queue._heartbeat_sync_with_cancel_check(lease, 30)

  assert (ok, cancel_requested) == (False, False)


async def test_mark_cancelled_sets_terminal_status(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  ok = await task_queue.mark_cancelled(lease)

  assert ok is True
  row = await task_queue.get_task(task_id)
  assert row["status"] == "cancelled"
  assert row["finished_at"] is not None


async def test_mark_cancelled_is_fenced_rejected_for_a_stale_lease(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  stale_lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  # Un autre worker reprend la tâche entre-temps (nouveau lease_token).
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_tasks SET lease_token = lease_token + 1, locked_by='worker-b' WHERE id=%s", (stale_lease.task_id,),
    )
    await conn.commit()

  ok = await task_queue.mark_cancelled(stale_lease)

  assert ok is False
  row = await task_queue.get_task(task_id)
  assert row["status"] != "cancelled"


async def test_a_cancelled_task_cannot_be_claimed_again(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  await task_queue.mark_cancelled(lease)

  reclaimed = await task_queue.claim_next_task(queue_name, "worker-b", lease_seconds=30, max_concurrent_per_user=5)
  assert reclaimed is None


# ── ProgressReporter (brief, suite tâche 6, 2026-11-18) — débit limité ──────

async def test_progress_reporter_writes_on_first_call(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])
  reporter = task_queue.ProgressReporter(lease, min_interval_seconds=100.0)

  reporter.report_soon({"status": "downloading", "message": "50%"})
  await asyncio.sleep(0.05)  # laisse le fire-and-forget s'exécuter

  row = await task_queue.get_task(task_id)
  assert row["progress"] == {"status": "downloading", "message": "50%"}


async def test_progress_reporter_rate_limits_rapid_successive_calls(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])
  reporter = task_queue.ProgressReporter(lease, min_interval_seconds=100.0)

  reporter.report_soon({"status": "downloading", "message": "1%"})
  await asyncio.sleep(0.05)
  reporter.report_soon({"status": "downloading", "message": "2%"})  # trop tôt, ignoré
  await asyncio.sleep(0.05)

  row = await task_queue.get_task(task_id)
  assert row["progress"] == {"status": "downloading", "message": "1%"}  # pas "2%"


async def test_progress_reporter_writes_again_after_the_interval_elapses(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])
  reporter = task_queue.ProgressReporter(lease, min_interval_seconds=0.05)

  reporter.report_soon({"status": "downloading", "message": "1%"})
  await asyncio.sleep(0.15)
  reporter.report_soon({"status": "downloading", "message": "2%"})
  await asyncio.sleep(0.05)

  row = await task_queue.get_task(task_id)
  assert row["progress"] == {"status": "downloading", "message": "2%"}


async def test_fail_task_fenced_rejected_for_stale_lease(make_user, queue_name):
  user_id = await make_user()
  await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  stale_lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"] - 1)  # jeton faux

  ok = await task_queue.fail_task(stale_lease, "boom", task_queue.PERMANENT)
  assert ok is False


# ── Retry transitoire / terminal ─────────────────────────────────────────────

async def test_fail_task_transient_requeues_with_backoff(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name, max_attempts=3)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  ok = await task_queue.fail_task(lease, "panne réseau", task_queue.TRANSIENT, backoff_seconds=1)
  assert ok is True

  row = await task_queue.get_task(task_id)
  assert row["status"] == "queued"
  assert row["locked_by"] is None
  assert row["error_kind"] == "transient"


async def test_fail_task_permanent_never_retries(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name, max_attempts=3)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  await task_queue.fail_task(lease, "entrée invalide", task_queue.PERMANENT)

  row = await task_queue.get_task(task_id)
  assert row["status"] == "failed"


async def test_fail_task_transient_becomes_terminal_after_max_attempts(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name, max_attempts=1)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  await task_queue.fail_task(lease, "panne réseau persistante", task_queue.TRANSIENT, backoff_seconds=1)

  row = await task_queue.get_task(task_id)
  assert row["status"] == "failed"  # attempt(1) >= max_attempts(1), plus de retry


# ── Reaper (worker mort/gelé) ─────────────────────────────────────────────────

async def test_reap_requeues_task_with_expired_lease(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name, max_attempts=3)
  await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_tasks SET leased_until = now() - interval '1 second' WHERE id=%s", (task_id,))
    await conn.commit()

  reaped = await task_queue.reap_stalled_tasks("reaper-test")
  assert reaped >= 1

  row = await task_queue.get_task(task_id)
  assert row["status"] == "queued"
  assert row["locked_by"] is None


async def test_concurrent_reapers_never_requeue_the_same_task_twice(make_user, queue_name):
  """Pas de verrou d'exclusivité entre reapers (brief phase A, résistance,
  2026-11-18 — un verrou pg_advisory tenu par un worker tué non proprement
  bloquait TOUT reaper, délai non borné) : l'UPDATE lui-même est l'exclusion
  — deux UPDATE concurrents sur la même ligne se sérialisent au niveau
  PostgreSQL (MVCC), et le second, une fois débloqué, relit un WHERE qui ne
  correspond plus (status n'est plus 'leased'/'running') — donc aucun des
  deux ne peut la reprendre une seconde fois."""
  import asyncio as _asyncio

  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name, max_attempts=3)
  await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_tasks SET leased_until = now() - interval '1 second' WHERE id=%s", (task_id,))
    await conn.commit()

  counts = await _asyncio.gather(
    task_queue.reap_stalled_tasks("reaper-a"),
    task_queue.reap_stalled_tasks("reaper-b"),
  )
  assert sum(counts) == 1  # jamais les deux à 1 (double reprise), jamais les deux à 0 (perdue)

  row = await task_queue.get_task(task_id)
  assert row["status"] == "queued"
  assert row["attempt"] == 1  # le reap ne touche jamais `attempt` (seul claim_next_task le fait)


async def test_reap_fails_task_terminally_once_attempts_exhausted(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name, max_attempts=1)
  await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_tasks SET leased_until = now() - interval '1 second' WHERE id=%s", (task_id,))
    await conn.commit()

  await task_queue.reap_stalled_tasks("reaper-test")

  row = await task_queue.get_task(task_id)
  assert row["status"] == "failed"


# ── Équité par utilisateur (brief phase A, point 4) ──────────────────────────

async def test_fairness_prefers_user_with_fewer_running_tasks(make_user, queue_name):
  busy_user = await make_user()
  quiet_user = await make_user()

  # busy_user : 3 tâches déjà prises (leased/running) avant que quiet_user
  # n'en pose une seule — sans équité, la file traiterait quiet_user en
  # dernier (créé après) ; avec équité, il doit passer AVANT toute AUTRE
  # tâche encore en file de busy_user.
  for _ in range(3):
    tid = await _enqueue(busy_user, queue_name)
    await task_queue.claim_next_task(queue_name, "worker-busy", lease_seconds=60, max_concurrent_per_user=10)
  extra_busy_task = await _enqueue(busy_user, queue_name)  # encore en attente
  quiet_task = await _enqueue(quiet_user, queue_name)

  next_claimed = await task_queue.claim_next_task(queue_name, "worker-free", lease_seconds=60, max_concurrent_per_user=10)
  assert str(next_claimed["id"]) == quiet_task
  assert str(next_claimed["id"]) != extra_busy_task


async def test_max_concurrent_per_user_cap_blocks_further_claims(make_user, queue_name):
  user_id = await make_user()
  for _ in range(2):
    await _enqueue(user_id, queue_name)
    await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=60, max_concurrent_per_user=2)
  third_task = await _enqueue(user_id, queue_name)

  # Déjà 2 tâches leased/running pour cet utilisateur, plafond=2 : la 3e ne
  # doit pas être prenable même si rien d'autre n'est en file.
  blocked = await task_queue.claim_next_task(queue_name, "worker-b", lease_seconds=60, max_concurrent_per_user=2)
  assert blocked is None

  row = await task_queue.get_task(third_task)
  assert row["status"] == "queued"


# ── force=true une seule fois (brief phase A, point 2) ───────────────────────

async def test_mark_forced_step_done_is_idempotent(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)

  await task_queue.mark_forced_step_done(task_id, "gemini")
  await task_queue.mark_forced_step_done(task_id, "gemini")  # 2e appel, ne doit pas dupliquer

  row = await task_queue.get_task(task_id)
  assert row["forced_steps_done"] == ["gemini"]


# ── Annulation / libération volontaire ──────────────────────────────────────

async def test_cancel_task_sets_flag_readable_by_worker(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)

  ok = await task_queue.cancel_task(task_id)
  assert ok is True

  row = await task_queue.get_task(task_id)
  assert row["cancel_requested"] is True


async def test_release_task_returns_to_queued_for_resume(make_user, queue_name):
  user_id = await make_user()
  task_id = await _enqueue(user_id, queue_name)
  claimed = await task_queue.claim_next_task(queue_name, "worker-a", lease_seconds=30, max_concurrent_per_user=5)
  lease = task_queue.TaskLease(str(claimed["id"]), "worker-a", claimed["lease_token"])

  ok = await task_queue.release_task(lease)
  assert ok is True

  row = await task_queue.get_task(task_id)
  assert row["status"] == "queued"
  assert row["locked_by"] is None


async def test_get_latest_task_for_entity_returns_the_most_recent_one(make_user, queue_name):
  """brief tâche 1, 2026-11-18 : une source clipper a une tâche par
  création/retry — l'état "réel" affiché doit toujours être celui de la
  PLUS RÉCENTE, pas la première historique."""
  user_id = await make_user()
  entity_id = str(uuid.uuid4())
  await _enqueue(user_id, queue_name, related_entity_type="clipper_source", related_entity_id=entity_id)
  second_id = await _enqueue(user_id, queue_name, related_entity_type="clipper_source", related_entity_id=entity_id)

  found = await task_queue.get_latest_task_for_entity("clipper_source", entity_id)
  assert found is not None
  assert str(found["id"]) == second_id


async def test_get_latest_task_for_entity_returns_none_when_absent(real_db):
  found = await task_queue.get_latest_task_for_entity("clipper_source", str(uuid.uuid4()))
  assert found is None


# ── Créneaux de ressources (brief phase B, tâche 2, 2026-11-18) ─────────────

@pytest.fixture
async def resource_name(real_db):
  """Nom unique par test — nettoie ses créneaux ET l'éventuel état du
  disjoncteur du même nom en fin de test, pour ne jamais laisser de ligne
  orpheline entre deux tests."""
  name = f"test-resource-{uuid.uuid4().hex[:10]}"
  yield name
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_task_resource_slots WHERE resource_name = %s", (name,))
    await conn.execute("DELETE FROM orphee_circuit_breaker_state WHERE resource_name = %s", (name,))
    await conn.commit()


async def _claim(user_id: str, queue: str) -> "task_queue.TaskLease":
  """Enfile ET prend une tâche fraîche en un appel — la plupart des tests de
  créneaux/disjoncteur n'ont besoin que d'un bail valide, pas du détail de
  la tâche elle-même."""
  await _enqueue(user_id, queue)
  claimed = await task_queue.claim_next_task(queue, task_queue.new_worker_id(), lease_seconds=30, max_concurrent_per_user=5)
  return task_queue.TaskLease(str(claimed["id"]), claimed["locked_by"], claimed["lease_token"])


async def test_ensure_resource_slots_creates_exactly_capacity_rows(resource_name):
  await task_queue.ensure_resource_slots(resource_name, 3)
  summary = await task_queue.get_resource_slots_summary()
  row = next(r for r in summary if r["resource_name"] == resource_name)
  assert row["capacity"] == 3
  assert row["held"] == 0


async def test_ensure_resource_slots_shrinks_free_slots_only(resource_name, make_user, queue_name):
  await task_queue.ensure_resource_slots(resource_name, 3)
  user_id = await make_user()
  lease = await _claim(user_id, queue_name)
  await task_queue.acquire_resource_slot(resource_name, lease)  # occupe un des 3

  await task_queue.ensure_resource_slots(resource_name, 1)  # shrink en dessous de l'occupé

  summary = await task_queue.get_resource_slots_summary()
  row = next(r for r in summary if r["resource_name"] == resource_name)
  # Le créneau occupé n'a jamais été retiré, même si la capacité demandée (1)
  # est inférieure au nombre de créneaux occupés (brief : "jamais un créneau
  # occupé, il se libère normalement à la fin de son utilisation").
  assert row["held"] == 1


async def test_acquire_resource_slot_never_exceeds_capacity(resource_name, make_user, queue_name):
  await task_queue.ensure_resource_slots(resource_name, 2)
  user_id = await make_user()
  leases = [await _claim(user_id, queue_name) for _ in range(3)]

  results = [await task_queue.acquire_resource_slot(resource_name, lease) for lease in leases]

  assert sorted(results) == [False, True, True]  # 2 créneaux -> 2 gagnent, 1 échoue


async def test_release_resource_slot_frees_it_for_the_next_acquirer(resource_name, make_user, queue_name):
  await task_queue.ensure_resource_slots(resource_name, 1)
  user_id = await make_user()
  lease_a = await _claim(user_id, queue_name)
  lease_b = await _claim(user_id, queue_name)
  assert await task_queue.acquire_resource_slot(resource_name, lease_a) is True
  assert await task_queue.acquire_resource_slot(resource_name, lease_b) is False

  await task_queue.release_resource_slot(resource_name, lease_a)

  assert await task_queue.acquire_resource_slot(resource_name, lease_b) is True


async def test_release_resource_slot_is_fenced_to_its_own_lease(resource_name, make_user, queue_name):
  """Un bail périmé (ex. tâche reprise par un autre worker) ne doit jamais
  pouvoir libérer le créneau tenu par le NOUVEAU détenteur (brief phase B,
  tâche 2 : même esprit que le fencing de task_queue._fenced_update)."""
  await task_queue.ensure_resource_slots(resource_name, 1)
  user_id = await make_user()
  stale_lease = await _claim(user_id, queue_name)
  await task_queue.acquire_resource_slot(resource_name, stale_lease)

  fake_other_lease = task_queue.TaskLease(stale_lease.task_id, "someone-else", stale_lease.lease_token + 1)
  await task_queue.release_resource_slot(resource_name, fake_other_lease)  # bail différent -> no-op

  summary = await task_queue.get_resource_slots_summary()
  row = next(r for r in summary if r["resource_name"] == resource_name)
  assert row["held"] == 1  # toujours tenu par stale_lease


async def test_release_orphaned_resource_slots_frees_a_slot_held_by_a_dead_task(resource_name, make_user, queue_name):
  """Simule un crash (brief phase B, tâche 2) : le bail n'a plus le statut
  leased/running (ex. reap_stalled_tasks l'a déjà repris) — le créneau doit
  être libéré même sans jamais rappeler release_resource_slot explicitement."""
  await task_queue.ensure_resource_slots(resource_name, 1)
  user_id = await make_user()
  lease = await _claim(user_id, queue_name)
  await task_queue.acquire_resource_slot(resource_name, lease)

  # "Crash" simulé : la tâche repasse en queued sans jamais libérer son
  # créneau elle-même (c'est justement ce que le reaper doit détecter).
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_tasks SET status = 'queued' WHERE id = %s", (lease.task_id,))
    await conn.commit()

  freed = await task_queue.release_orphaned_resource_slots()
  assert freed >= 1

  summary = await task_queue.get_resource_slots_summary()
  row = next(r for r in summary if r["resource_name"] == resource_name)
  assert row["held"] == 0


async def test_requeue_without_consuming_attempt_does_not_increment_attempt(make_user, queue_name):
  user_id = await make_user()
  lease = await _claim(user_id, queue_name)
  before = await task_queue.get_task(lease.task_id)
  assert before["attempt"] == 1  # claim_next_task l'a déjà incrémenté à 1

  ok = await task_queue.requeue_without_consuming_attempt(lease, delay_seconds=0.01)
  assert ok is True

  after = await task_queue.get_task(lease.task_id)
  assert after["status"] == "queued"
  assert after["locked_by"] is None
  assert after["attempt"] == 0  # annule l'incrément de claim_next_task : pas une vraie tentative


# ── Disjoncteur (brief phase B, tâche 2, 2026-11-18) ────────────────────────

async def test_circuit_breaker_starts_closed(resource_name, make_user, queue_name):
  user_id = await make_user()
  lease = await _claim(user_id, queue_name)
  assert await task_queue.circuit_breaker_may_proceed(resource_name, lease) is True


async def test_circuit_breaker_opens_after_threshold_consecutive_failures(resource_name):
  from app.config import PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD
  result = None
  for _ in range(PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD):
    result = await task_queue.circuit_breaker_record_failure(resource_name)
  assert result["state"] == "open"
  assert result["just_opened"] is True

  state = await task_queue.get_circuit_breaker_state(resource_name)
  assert state["state"] == "open"


async def test_circuit_breaker_just_opened_is_only_true_once(resource_name):
  from app.config import PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD
  for _ in range(PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD):
    result = await task_queue.circuit_breaker_record_failure(resource_name)
  assert result["just_opened"] is True

  # Un échec SUPPLÉMENTAIRE alors que déjà ouvert ne doit pas re-déclencher
  # just_opened=True (sinon une alerte admin repartirait à chaque échec).
  again = await task_queue.circuit_breaker_record_failure(resource_name)
  assert again["just_opened"] is False


async def test_circuit_breaker_blocks_while_open(resource_name, make_user, queue_name):
  from app.config import PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD
  for _ in range(PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD):
    await task_queue.circuit_breaker_record_failure(resource_name)

  user_id = await make_user()
  lease = await _claim(user_id, queue_name)
  assert await task_queue.circuit_breaker_may_proceed(resource_name, lease) is False


async def test_circuit_breaker_success_resets_to_closed(resource_name, make_user, queue_name):
  from app.config import PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD
  for _ in range(PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD):
    await task_queue.circuit_breaker_record_failure(resource_name)

  await task_queue.circuit_breaker_record_success(resource_name)

  user_id = await make_user()
  lease = await _claim(user_id, queue_name)
  assert await task_queue.circuit_breaker_may_proceed(resource_name, lease) is True
  state = await task_queue.get_circuit_breaker_state(resource_name)
  assert state["consecutive_failures"] == 0


async def test_circuit_breaker_half_open_designates_a_single_probe(resource_name, make_user, queue_name):
  """Après le délai d'ouverture, exactement UNE tâche devient la sonde —
  toute autre tâche qui vérifie en même temps doit rester bloquée (brief
  phase B, tâche 2 : "demi-ouvert avec une seule tâche sonde")."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_circuit_breaker_state (resource_name, state, opened_at) "
      "VALUES (%s, 'open', now() - interval '1 hour')",
      (resource_name,),
    )
    await conn.commit()

  user_id = await make_user()
  probe_lease = await _claim(user_id, queue_name)
  other_lease = await _claim(user_id, queue_name)

  probe_may_proceed = await task_queue.circuit_breaker_may_proceed(resource_name, probe_lease)
  other_may_proceed = await task_queue.circuit_breaker_may_proceed(resource_name, other_lease)

  assert probe_may_proceed is True
  assert other_may_proceed is False  # la sonde est déjà désignée, pas cette tâche

  state = await task_queue.get_circuit_breaker_state(resource_name)
  assert state["state"] == "half_open"
  assert str(state["half_open_probe_task_id"]) == probe_lease.task_id


async def test_circuit_breaker_half_open_probe_failure_reopens_immediately(resource_name, make_user, queue_name):
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_circuit_breaker_state (resource_name, state, opened_at) VALUES (%s, 'half_open', now())",
      (resource_name,),
    )
    await conn.commit()

  result = await task_queue.circuit_breaker_record_failure(resource_name)
  # Un seul échec suffit à refermer en 'open' depuis half_open — pas besoin
  # de ré-accumuler tout le seuil (brief phase B, tâche 2).
  assert result["state"] == "open"
  assert result["just_opened"] is True


# ── Déduplication de l'alerte admin (brief phase B, tâche 2) ────────────────

async def test_circuit_breaker_should_alert_true_then_false_until_dedup_window_elapses(resource_name):
  await task_queue.circuit_breaker_record_failure(resource_name)  # crée la ligne

  first = await task_queue.circuit_breaker_should_alert(resource_name, dedup_seconds=3600)
  second = await task_queue.circuit_breaker_should_alert(resource_name, dedup_seconds=3600)

  assert first is True
  assert second is False  # même ouverture, dans la fenêtre de déduplication


async def test_circuit_breaker_should_alert_true_again_after_dedup_window_elapses(resource_name):
  await task_queue.circuit_breaker_record_failure(resource_name)

  first = await task_queue.circuit_breaker_should_alert(resource_name, dedup_seconds=0)
  second = await task_queue.circuit_breaker_should_alert(resource_name, dedup_seconds=0)

  assert first is True
  assert second is True  # fenêtre nulle -> jamais dédupliqué
