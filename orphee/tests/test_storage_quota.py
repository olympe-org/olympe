"""Quota d'espace (éviction des plus anciens, jamais de blocage) et limite
quotidienne de rendus. SQL réel pour l'éviction (lignes de test supprimées en
fin de test) ; limite quotidienne testée en logique pure + via l'API."""
import uuid
from datetime import datetime, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from app import admin_settings, montage_store, montage_task_handler
from app.config import DATABASE_URL
from app.services import email
from app.storage import quota
from app.storage.settings import GB, MB, load_policy

pytestmark = pytest.mark.asyncio


def _async(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())


async def _execute(query, params=()):
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cursor = await conn.execute(query, params)
    rows = await cursor.fetchall() if cursor.description else []
    await conn.commit()
  return rows


@pytest.fixture
async def user():
  try:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, connect_timeout=2):
      pass
  except Exception:
    pytest.skip("Pas de PostgreSQL réel joignable.")
  user_id = str(uuid.uuid4())
  await _execute("INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')",
                 (user_id, f"quota-test-{uuid.uuid4().hex[:10]}"))
  yield {"id": user_id, "is_admin": False, "storage_quota_bytes": None, "render_daily_limit": None}
  await _execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))


async def _render(user_id, size_mb, age_hours, downloaded_minutes_ago=None, file_state="available"):
  batch = await montage_store.create_batch(user_id, None, "t")
  scene = await montage_store.create_scene(user_id, {"k": 1})
  render = await montage_store.create_render(user_id, str(batch["id"]), str(scene["id"]), None, None)
  await _execute(
    """
    UPDATE orphee_montage_renders SET status = 'done', file_size_bytes = %s, file_state = %s,
      finished_at = now() - make_interval(hours => %s),
      last_downloaded_at = CASE WHEN %s::int IS NULL THEN NULL ELSE now() - make_interval(mins => %s::int) END
    WHERE id = %s
    """,
    (size_mb * MB, file_state, age_hours, downloaded_minutes_ago, downloaded_minutes_ago, str(render["id"])),
  )
  return str(render["id"])


async def _state(render_id):
  return (await _execute("SELECT file_state, status, file_deleted_reason FROM orphee_montage_renders WHERE id = %s", (render_id,)))[0]


@pytest.fixture
def mails(monkeypatch):
  sent = []
  monkeypatch.setattr(email, "send_render_eviction_notice", lambda uid, n: sent.append((uid, n)) or _async(None)())
  return sent


def _with_quota(user, mb):
  return {**user, "storage_quota_bytes": mb * MB}


# ── Éviction ─────────────────────────────────────────────────────────────────

async def test_default_quota_is_2_gb(user):
  assert quota.effective_quota_bytes(user, await load_policy()) == 2 * GB


async def test_a_per_user_override_replaces_the_global_quota(user):
  assert quota.effective_quota_bytes(_with_quota(user, 500), await load_policy()) == 500 * MB


async def test_under_quota_nothing_is_evicted(user, mails):
  await _render(user["id"], 100, age_hours=100)
  result = await quota.evict_for_user(_with_quota(user, 500), [])
  assert result.evicted == [] and mails == []


async def test_oldest_videos_go_first_until_back_under_the_quota(user, mails):
  oldest, old, newer, newest = [await _render(user["id"], 100, h) for h in (500, 400, 300, 200)]   # 400 Mo, quota 250
  result = await quota.evict_for_user(_with_quota(user, 250), [])
  assert result.evicted == [oldest, old]                       # 400 → 200 Mo : repassé sous 250, on s'arrête
  assert (await _state(oldest))["file_state"] == "evicted" and (await _state(old))["file_deleted_reason"] == "quota"
  assert (await _state(newer))["file_state"] == "available" and (await _state(newest))["file_state"] == "available"
  assert (await _state(oldest))["status"] == "done"             # l'historique reste (métadonnées conservées)
  assert await quota.used_bytes(user["id"]) == 200 * MB


async def test_a_video_younger_than_24_hours_is_never_evicted(user, mails):
  young = await _render(user["id"], 600, age_hours=23)
  old = await _render(user["id"], 100, age_hours=300)
  result = await quota.evict_for_user(_with_quota(user, 200), [])
  assert result.evicted == [old] and (await _state(young))["file_state"] == "available"
  assert result.over_quota_bytes > 0                          # dépassement toléré : aucun autre candidat


async def test_the_render_that_just_finished_is_never_evicted_even_if_old_enough(user, mails):
  just_finished = await _render(user["id"], 600, age_hours=50)
  other = await _render(user["id"], 100, age_hours=40)
  result = await quota.evict_for_user(_with_quota(user, 300), [just_finished])
  assert just_finished not in result.evicted and result.evicted == [other]
  assert (await _state(just_finished))["file_state"] == "available"


async def test_a_video_being_downloaded_is_never_evicted(user, mails):
  reading = await _render(user["id"], 500, age_hours=500, downloaded_minutes_ago=2)
  other = await _render(user["id"], 100, age_hours=100)
  result = await quota.evict_for_user(_with_quota(user, 300), [])
  assert result.evicted == [other] and (await _state(reading))["file_state"] == "available"


async def test_the_excess_is_tolerated_when_nothing_can_be_evicted(user, mails):
  await _render(user["id"], 900, age_hours=2)
  result = await quota.evict_for_user(_with_quota(user, 100), [])
  assert result.evicted == [] and result.over_quota_bytes == 800 * MB and mails == []


async def test_one_summary_mail_per_eviction(user, mails):
  for hours in (500, 400, 300):
    await _render(user["id"], 100, hours)
  result = await quota.evict_for_user(_with_quota(user, 100), [])
  assert len(result.evicted) == 2 and mails == [(user["id"], 2)]       # un mail, avec le total


async def test_a_failing_mail_never_cancels_the_eviction(user, monkeypatch):
  oldest = await _render(user["id"], 300, 500)
  await _render(user["id"], 100, 300)
  async def boom(*a):
    raise RuntimeError("resend down")
  monkeypatch.setattr(email, "send_render_eviction_notice", boom)
  result = await quota.evict_for_user(_with_quota(user, 200), [])
  assert result.evicted == [oldest] and not result.mail_sent


async def test_quota_zero_means_no_quota(user, mails):
  await _render(user["id"], 900, 500)
  assert (await quota.evict_for_user(_with_quota(user, 0), [])).evicted == []


async def test_files_already_gone_do_not_count(user):
  await _render(user["id"], 900, 500, file_state="expired")
  assert await quota.used_bytes(user["id"]) == 0


async def test_a_finished_batch_triggers_one_eviction_pass_protecting_its_own_renders(user, mails, monkeypatch):
  old = await _render(user["id"], 300, 500)
  mine = await _render(user["id"], 300, 30)
  batch_id = str((await _execute("SELECT batch_id FROM orphee_montage_renders WHERE id = %s", (mine,)))[0]["batch_id"])
  monkeypatch.setattr(montage_task_handler, "send_montage_batch_report", _async(None))
  # le lot « fini » ne contient que `mine` : l'ancienne vidéo est évincée, jamais celle du lot
  await _execute("UPDATE orphee_users SET storage_quota_bytes = %s WHERE id = %s", (350 * MB, user["id"]))
  await montage_task_handler.finalize_batch_if_complete(batch_id)
  assert (await _state(old))["file_state"] == "evicted" and (await _state(mine))["file_state"] == "available"
  assert mails == [(user["id"], 1)]
  await montage_task_handler.finalize_batch_if_complete(batch_id)     # lot déjà clôturé : ni second mail ni seconde éviction
  assert mails == [(user["id"], 1)]


# ── Téléchargements simples : comptés et évincés comme les rendus ───────────

async def _job(user_id, size_mb, age_hours, file_state="available"):
  job_id = str(uuid.uuid4())
  await _execute(
    "INSERT INTO orphee_jobs (id, user_id, title, status, file_size_bytes, file_state, finished_at) "
    "VALUES (%s, %s, 'dl', 'done', %s, %s, now() - make_interval(hours => %s))",
    (job_id, user_id, size_mb * MB, file_state, age_hours),
  )
  return job_id


async def test_downloads_count_in_the_quota_and_expired_ones_do_not(user):
  await _render(user["id"], 100, 5)
  await _job(user["id"], 200, 5)
  await _job(user["id"], 900, 500, file_state="expired")
  assert await quota.used_bytes(user["id"]) == 300 * MB


async def test_eviction_takes_the_oldest_of_renders_and_downloads_together(user, mails):
  old_job = await _job(user["id"], 100, 500)
  old_render = await _render(user["id"], 100, 400)
  new_job = await _job(user["id"], 100, 300)
  result = await quota.evict_for_user(_with_quota(user, 150), [])
  assert result.evicted == [old_job, old_render]                         # 300 → 100 Mo, ordre d'ancienneté
  row = (await _execute("SELECT file_state, file_deleted_reason, status FROM orphee_jobs WHERE id = %s", (old_job,)))[0]
  assert (row["file_state"], row["file_deleted_reason"], row["status"]) == ("evicted", "quota", "done")   # la ligne reste
  assert (await _execute("SELECT file_state FROM orphee_jobs WHERE id = %s", (new_job,)))[0]["file_state"] == "available"
  assert mails == [(user["id"], 2)]


async def test_a_download_younger_than_24_hours_is_never_evicted(user, mails):
  young = await _job(user["id"], 600, 23)
  result = await quota.evict_for_user(_with_quota(user, 100), [])
  assert result.evicted == [] and (await _execute("SELECT file_state FROM orphee_jobs WHERE id = %s", (young,)))[0]["file_state"] == "available"


async def test_the_download_that_just_finished_is_protected(user, mails):
  just_done = await _job(user["id"], 600, 50)
  other = await _job(user["id"], 100, 40)
  result = await quota.evict_for_user(_with_quota(user, 300), [just_done])
  assert result.evicted == [other]


async def test_my_videos_list_mixes_renders_and_downloads(user):
  render = await _render(user["id"], 10, 10)
  job = await _job(user["id"], 10, 5)
  rows = await quota.list_user_videos(user["id"], 10, 0)
  assert [(r["kind"], str(r["id"])) for r in rows] == [("download", job), ("render", render)]


# ── Limite quotidienne ──────────────────────────────────────────────────────

NOON = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


async def test_the_limit_is_disabled_by_default(user):
  await quota.assert_within_daily_limit(user, 1000)


def _limited(monkeypatch, limit, used):
  async def effective(key, fallback, as_of=None):
    return limit if key == "render_daily_limit" else fallback
  monkeypatch.setattr(admin_settings, "get_effective", effective)
  monkeypatch.setattr(quota, "renders_today", _async(used))


async def test_within_the_limit_is_accepted(user, monkeypatch):
  _limited(monkeypatch, 5, 4)
  await quota.assert_within_daily_limit(user, 1, NOON)


async def test_beyond_the_limit_is_refused_with_a_clear_message_and_the_reset_time(user, monkeypatch):
  _limited(monkeypatch, 5, 5)
  with pytest.raises(quota.RenderLimitReached) as exc:
    await quota.assert_within_daily_limit(user, 1, NOON)
  detail = exc.value.to_dict()
  assert detail["code"] == "RENDER_LIMIT_REACHED" and detail["limit"] == 5 and detail["used"] == 5
  assert "00:00" in detail["message"] and "heure de Paris" in detail["message"]
  assert detail["resets_at"] == "2026-11-19T23:00:00+00:00"        # minuit à Paris (UTC+1 en novembre)


async def test_a_batch_is_all_or_nothing(user, monkeypatch):
  _limited(monkeypatch, 5, 3)
  await quota.assert_within_daily_limit(user, 2, NOON)             # 3 + 2 = 5 : accepté
  with pytest.raises(quota.RenderLimitReached) as exc:
    await quota.assert_within_daily_limit(user, 3, NOON)           # 3 + 3 = 6 : le lot ENTIER est refusé
  assert exc.value.requested == 3 and "2 rendu(s)" in exc.value.action


async def test_a_per_user_override_wins_over_the_global_limit_even_to_unlock(user, monkeypatch):
  _limited(monkeypatch, 2, 10)
  with pytest.raises(quota.RenderLimitReached):
    await quota.assert_within_daily_limit(user, 1, NOON)
  await quota.assert_within_daily_limit({**user, "render_daily_limit": 0}, 1, NOON)        # 0 = illimité pour lui
  await quota.assert_within_daily_limit({**user, "render_daily_limit": 50}, 1, NOON)


async def test_admin_accounts_are_exempt(user, monkeypatch):
  _limited(monkeypatch, 1, 99)
  await quota.assert_within_daily_limit({**user, "is_admin": True}, 5, NOON)


def test_the_day_follows_paris_time_across_the_daylight_saving_change():
  start, end = quota.day_bounds(datetime(2026, 3, 29, 12, 0, tzinfo=timezone.utc))   # jour du passage à l'heure d'été
  assert (end - start).total_seconds() == 23 * 3600
  start, end = quota.day_bounds(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc))
  assert start.isoformat() == "2026-06-30T22:00:00+00:00"


async def test_renders_of_the_day_are_counted_in_the_database(user):
  for _ in range(3):
    await _render(user["id"], 1, 0)
  assert await quota.renders_today(user["id"]) == 3
  assert await quota.renders_today(user["id"], datetime(2030, 1, 1, tzinfo=timezone.utc)) == 0   # jour suivant : remis à zéro


async def test_user_limits_can_be_set_and_reset(user):
  row = await quota.set_user_limits(user["id"], 5.0, 7, False, False)
  assert row["storage_quota_bytes"] == 5 * GB and row["render_daily_limit"] == 7
  row = await quota.set_user_limits(user["id"], None, None, True, True)
  assert row["storage_quota_bytes"] is None and row["render_daily_limit"] is None
