"""Réservation d'espace disque : estimation, atomicité sous concurrence, refus
quand l'espace manque, libération (fin de tâche, crash), seuils 75 % / 85 %.
Faux disque ; PostgreSQL réel pour l'atomicité (skip si indisponible)."""
import asyncio
import dataclasses
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import admin_settings, task_queue
from app.config import DATABASE_URL
from app.services import email
from app.storage import cleaner, fsops, reservations, retention
from app.storage.settings import GB, MB, load_policy

pytestmark = pytest.mark.asyncio

_real_reservation = reservations.reservation  # l'autouse `reserved` (conftest) remplace l'attribut


def _async(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture
async def policy(monkeypatch):
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  # Seuil de blocage relevé : ces tests règlent le disponible à l'octet près sur
  # un disque quasi plein ; le blocage à 85 % a ses propres tests (`policy_85`).
  return dataclasses.replace(await load_policy(), block_threshold_percent=100.0)


@pytest.fixture
def policy_85(policy):
  return dataclasses.replace(policy, block_threshold_percent=85.0)


def _disk(total_gb, used_percent):
  total = int(total_gb * GB)
  used = int(total * used_percent / 100)
  return fsops.DiskUsage(total=total, used=used, free=total - used)


# ── Estimation ──────────────────────────────────────────────────────────────

async def test_render_estimate_uses_the_measured_coefficient_and_a_working_margin(policy):
  one_minute = reservations.estimate_render(policy, output_minutes=1, source_minutes=1)
  assert one_minute >= 55 * MB * 1.5                      # 55 Mo/min mesurés (≈ 46-53) × facteur de travail
  assert reservations.estimate_render(policy, 2, 2) > one_minute


async def test_analysis_estimate_grows_with_the_duration_and_without_native_variants(policy):
  short, long_ = (reservations.estimate_analysis(policy, m) for m in (10, 60))
  assert long_ > short
  assert reservations.estimate_analysis(policy, 60, native_variants=False) > long_   # + 1080p transitoire


async def test_every_task_reserves_at_least_a_minimum(policy):
  assert reservations.estimate_transcribe(policy, 0) == reservations.MIN_RESERVATION_BYTES
  assert reservations.estimate_download(policy, None) >= reservations.MIN_RESERVATION_BYTES


async def test_available_space_is_free_minus_reservations_minus_margin(policy):
  state = reservations.compute_state(_disk(50, 40), reserved=2 * GB, policy=policy)   # 30 Go libres
  assert state.available == int(30 * GB) - 2 * GB - policy.safety_margin_bytes
  assert not state.blocked


@pytest.mark.parametrize("percent,blocked", [(74, False), (84.9, False), (85, True), (97, True)])
async def test_new_tasks_are_blocked_from_85_percent(policy_85, percent, blocked):
  assert reservations.compute_state(_disk(50, percent), 0, policy_85).blocked is blocked


# ── Atomicité et refus (PostgreSQL réel, faux disque) ───────────────────────

@pytest.fixture
async def real_db():
  try:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, connect_timeout=2):
      pass
  except Exception:
    pytest.skip("Pas de PostgreSQL réel joignable.")
  made = []
  yield made
  async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
    await conn.execute("DELETE FROM orphee_storage_reservations WHERE task_id = ANY(%s::uuid[])", (made,))
    await conn.commit()


def _tid(made):
  task_id = str(uuid.uuid4())
  made.append(task_id)
  return task_id


async def _fake_disk_with_available(monkeypatch, policy, available_bytes):
  """Disque dont le disponible (libre − réservations réelles − marge) vaut exactement `available_bytes`."""
  reserved = await reservations.reserved_bytes()
  free = reserved + policy.safety_margin_bytes + available_bytes
  total = 1000 * GB
  monkeypatch.setattr(fsops, "disk_usage", lambda path=None: fsops.DiskUsage(total, total - free, free))


async def test_a_task_is_refused_when_the_space_is_insufficient(real_db, policy, monkeypatch):
  await _fake_disk_with_available(monkeypatch, policy, 100 * MB)
  assert await reservations.try_reserve(_tid(real_db), "t", 101 * MB, policy) is False
  assert await reservations.try_reserve(_tid(real_db), "t", 100 * MB, policy) is True


async def test_the_safety_margin_is_never_reserved(real_db, policy, monkeypatch):
  reserved = await reservations.reserved_bytes()
  total = 1000 * GB
  free = reserved + policy.safety_margin_bytes                 # disponible = 0
  monkeypatch.setattr(fsops, "disk_usage", lambda path=None: fsops.DiskUsage(total, total - free, free))
  assert await reservations.try_reserve(_tid(real_db), "t", 1, policy) is False


async def test_concurrent_reservations_never_exceed_the_available_space(real_db, policy, monkeypatch):
  await _fake_disk_with_available(monkeypatch, policy, 350 * MB)
  results = await asyncio.gather(*(reservations.try_reserve(_tid(real_db), "t", 100 * MB, policy) for _ in range(12)))
  assert sum(results) == 3                                     # 3 × 100 Mo tiennent dans 350 Mo, jamais 4


async def test_a_task_keeps_its_reservation_across_a_retry(real_db, policy, monkeypatch):
  await _fake_disk_with_available(monkeypatch, policy, 150 * MB)
  task = _tid(real_db)
  assert await reservations.try_reserve(task, "t", 100 * MB, policy) is True
  assert await reservations.try_reserve(task, "t", 100 * MB, policy) is True    # reprise : pas de seconde réservation
  assert await reservations.try_reserve(_tid(real_db), "t", 100 * MB, policy) is False


async def test_release_gives_the_space_back(real_db, policy, monkeypatch):
  await _fake_disk_with_available(monkeypatch, policy, 100 * MB)
  task = _tid(real_db)
  assert await reservations.try_reserve(task, "t", 100 * MB, policy)
  assert await reservations.try_reserve(_tid(real_db), "t", 100 * MB, policy) is False
  await reservations.release(task)
  await _fake_disk_with_available(monkeypatch, policy, 100 * MB)
  assert await reservations.try_reserve(_tid(real_db), "t", 100 * MB, policy) is True


async def test_nothing_is_reserved_above_the_blocking_threshold_even_for_a_tiny_task(real_db, policy_85, monkeypatch):
  monkeypatch.setattr(fsops, "disk_usage", lambda path=None: _disk(500, 86))
  assert await reservations.try_reserve(_tid(real_db), "t", 1, policy_85) is False
  monkeypatch.setattr(fsops, "disk_usage", lambda path=None: _disk(500, 80))
  assert await reservations.try_reserve(_tid(real_db), "t", 1, policy_85) is True


async def _insert_task(user_id, task_id, status):
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_tasks (id, task_type, queue_name, user_id, payload, status) VALUES (%s, 't', 'q', %s, %s, %s)",
      (task_id, user_id, Jsonb({}), status))
    await conn.commit()


async def test_the_reaper_frees_the_reservations_of_dead_tasks_only(real_db, policy, monkeypatch):
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    user_id = str(uuid.uuid4())
    await conn.execute("INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')",
                       (user_id, f"resa-{uuid.uuid4().hex[:8]}"))
    await conn.commit()
  try:
    alive, crashed, failed, ghost = (_tid(real_db) for _ in range(4))
    await _insert_task(user_id, alive, "running")
    await _insert_task(user_id, crashed, "queued")      # le reaper a remis la tâche d'un worker mort en file
    await _insert_task(user_id, failed, "failed")
    await _fake_disk_with_available(monkeypatch, policy, 10 * GB)
    for task in (alive, crashed, failed, ghost):          # `ghost` : tâche inexistante
      assert await reservations.try_reserve(task, "t", MB, policy)
    await reservations.release_orphaned()
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
      cursor = await conn.execute("SELECT task_id::text FROM orphee_storage_reservations WHERE task_id = ANY(%s::uuid[]) AND released_at IS NULL", (real_db,))
      still_held = {r["task_id"] for r in await cursor.fetchall()}
    assert still_held == {alive}
  finally:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
      await conn.execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))
      await conn.commit()


async def test_alert_is_deduplicated(real_db):
  key = f"test-alert-{uuid.uuid4().hex}"
  assert await reservations.should_alert(key, 3600) is True
  assert await reservations.should_alert(key, 3600) is False
  assert await reservations.should_alert(key, 0) is True      # fenêtre écoulée
  async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
    await conn.execute("DELETE FROM orphee_storage_alert_state WHERE alert_key = %s", (key,))
    await conn.commit()


# ── Gestionnaire de contexte (comportement d'une tâche) ─────────────────────

LEASE = task_queue.TaskLease("11111111-1111-1111-1111-111111111111", "w", 1)


@pytest.fixture
def fake_reserve(monkeypatch):
  state = {"ok": True, "reserved": [], "released": [], "alerts": 0, "blocked": False}
  monkeypatch.setattr(reservations, "try_reserve", lambda task, kind, needed, policy=None: state["reserved"].append((task, kind, needed)) or _async(state["ok"])())
  monkeypatch.setattr(reservations, "release", lambda task: state["released"].append(task) or _async(None)())
  monkeypatch.setattr(reservations, "current_state", lambda policy=None: _async(reservations.DiskState(100 * GB, 5 * GB, 95.0 if state["blocked"] else 60.0, 0, 0, state["blocked"]))())
  async def alert(key, dedup=0):
    state["alerts"] += 1
    return state["alerts"] == 1
  monkeypatch.setattr(reservations, "should_alert", alert)
  sent = []
  monkeypatch.setattr(email, "send_storage_alert", lambda pct, free: sent.append(pct) or _async(None)())
  state["sent"] = sent
  return state


async def test_insufficient_space_requeues_without_consuming_an_attempt(fake_reserve, policy):
  fake_reserve["ok"] = False
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt) as exc:
    async with _real_reservation(LEASE, "montage_render", 100 * MB):
      pytest.fail("la tâche ne doit pas démarrer")
  assert "Espace disque insuffisant" in str(exc.value) and exc.value.retry_delay_seconds == 60
  assert fake_reserve["released"] == []


async def test_the_reservation_is_released_after_success_and_after_a_crash(fake_reserve, policy):
  async with _real_reservation(LEASE, "montage_render", 100 * MB):
    pass
  with pytest.raises(RuntimeError):
    async with _real_reservation(LEASE, "montage_render", 100 * MB):
      raise RuntimeError("le rendu plante")
  assert fake_reserve["released"] == [LEASE.task_id] * 2


async def test_a_task_requeued_for_another_reason_releases_its_space(fake_reserve, policy):
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    async with _real_reservation(LEASE, "analysis", MB):
      raise task_queue.TaskRequeueWithoutAttempt("créneau plein", 5)
  assert fake_reserve["released"] == [LEASE.task_id]


async def test_one_admin_alert_when_the_disk_blocks_new_tasks(fake_reserve, policy):
  fake_reserve["ok"], fake_reserve["blocked"] = False, True
  for _ in range(3):
    with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
      async with _real_reservation(LEASE, "analysis", MB):
        pass
  assert fake_reserve["sent"] == [95.0]                          # trois tâches refusées, UNE alerte


async def test_without_a_lease_nothing_is_reserved(fake_reserve, policy):
  async with _real_reservation(None, "analysis", MB):
    pass
  assert fake_reserve["reserved"] == []


# ── Seuil de purge : 75 % ────────────────────────────────────────────────────

@pytest.fixture
def purge(monkeypatch):
  state = {"purged": [], "min_age": None}

  async def sources(ttl, **kw):
    return [{"id": f"s{i}"} for i in range(5)]

  async def purge_sources(rows, reason, dry_run=False):
    if not rows:
      return retention.PurgeResult(False)
    state["purged"].append(("source", rows[0]["id"], reason))
    return retention.PurgeResult(False, [retention.PurgeItem("source_files", rows[0]["id"], "p", 2 * GB, reason)])

  async def renders(ttl, user_id=None, only_before_age_hours=0.0, limit=None):
    state["min_age"] = only_before_age_hours
    return [{"id": f"r{i}"} for i in range(5)]

  async def purge_renders(rows, reason, state_name="expired", dry_run=False):
    state["purged"].append(("render", rows[0]["id"], reason))
    return retention.PurgeResult(False, [retention.PurgeItem("render", rows[0]["id"], "f", 1 * GB, reason)])

  monkeypatch.setattr(retention, "find_expirable_sources", sources)
  monkeypatch.setattr(retention, "purge_source_files", purge_sources)
  monkeypatch.setattr(retention, "find_expired_renders", renders)
  monkeypatch.setattr(retention, "purge_render_files", purge_renders)
  return state


async def test_below_75_percent_nothing_is_purged_in_advance(purge, policy):
  assert await cleaner.relieve_disk_pressure(policy, _disk(100, 74)) is None and purge["purged"] == []


async def test_at_75_percent_sources_go_first_oldest_access_first_and_it_stops_when_enough(purge, policy):
  result = await cleaner.relieve_disk_pressure(policy, _disk(100, 80))     # 80 % -> viser 73 % : 7 Go à libérer
  assert result["needed_bytes"] == pytest.approx(7 * GB, rel=0.01)
  assert [p[:2] for p in purge["purged"]] == [("source", "s0"), ("source", "s1"), ("source", "s2"), ("source", "s3")]
  assert all(p[2] == "disk_pressure" for p in purge["purged"]) and result["freed_bytes"] == 8 * GB


async def test_renders_are_only_touched_when_sources_are_not_enough_and_never_when_recent(purge, policy, monkeypatch):
  async def few_sources(ttl, **kw):
    return [{"id": "s0"}]
  monkeypatch.setattr(retention, "find_expirable_sources", few_sources)
  await cleaner.relieve_disk_pressure(policy, _disk(100, 80))
  kinds = [p[0] for p in purge["purged"]]
  assert kinds[0] == "source" and "render" in kinds
  assert purge["min_age"] == 24                                 # jamais un rendu de moins de 24 h


async def test_the_cleanup_pass_triggers_the_pressure_purge_and_alerts_when_blocked(monkeypatch, policy, purge):
  monkeypatch.setattr(fsops, "disk_usage", lambda path=None: _disk(100, 90))
  monkeypatch.setattr(reservations, "current_state", _async(reservations.DiskState(100, 10, 90.0, 0, 0, True)))
  alerts = []
  monkeypatch.setattr(reservations, "_alert_blocked", lambda state: alerts.append(state.used_percent) or _async(None)())
  for name, value in (("find_purged_with_files", []), ("find_tmp_candidates", []), ("find_orphans", []), ("purge_tmp", retention.PurgeResult(False)),
                      ("purge_orphans", retention.PurgeResult(False)), ("find_renders_to_notify", [])):
    monkeypatch.setattr(retention, name, _async(value))
  report = await cleaner.run_cleanup()
  assert report.pressure is not None and purge["purged"] and alerts == [90.0]
