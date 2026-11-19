"""Rétention — sémantique SQL RÉELLE (PostgreSQL du conteneur, comme
test_task_queue.py ; `skip` proprement si indisponible).

Chaque test crée SES propres lignes (utilisateur supprimé en fin de test, les
suppressions cascadent) et ne regarde/ne purge JAMAIS que ses identifiants :
la base de dev contient de vraies analyses que ces tests ne doivent pas
toucher."""
import os
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import montage_store
from app.config import DATABASE_URL
from app.storage import paths, retention

_real_touch_source = retention.touch_source  # l'autouse `touched` (conftest) remplace l'attribut du module

pytestmark = pytest.mark.asyncio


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
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL.")
  user_id = str(uuid.uuid4())
  await _execute(
    "INSERT INTO orphee_users (id, username, password_hash, email) VALUES (%s, %s, 'x', %s)",
    (user_id, f"retention-test-{uuid.uuid4().hex[:10]}", "retention-test@example.invalid"),
  )
  yield user_id
  await _execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))  # cascade : sources, rendus, tâches


async def _source(user_id, status="analyzed", accessed_hours_ago=100, purged=False):
  source_id = str(uuid.uuid4())
  await _execute(
    """
    INSERT INTO orphee_clipper_sources (id, user_id, url, source_webpage_url, platform, status, steps,
      requested_start_seconds, requested_end_seconds, last_accessed_at, updated_at, purged_at)
    VALUES (%s, %s, 'https://x', 'https://x', 'youtube', %s, %s, 0, 60,
      now() - make_interval(hours => %s), now() - make_interval(hours => %s), CASE WHEN %s THEN now() ELSE NULL END)
    """,
    (source_id, user_id, status, Jsonb({}), accessed_hours_ago, accessed_hours_ago, purged),
  )
  return source_id


async def _render(user_id, finished_days_ago=40, file_state="available", downloaded_minutes_ago=None):
  batch = await montage_store.create_batch(user_id, None, "t")
  scene = await montage_store.create_scene(user_id, {"k": 1})
  render = await montage_store.create_render(user_id, str(batch["id"]), str(scene["id"]), None, None)
  await _execute(
    """
    UPDATE orphee_montage_renders SET status = 'done', file_state = %s,
      finished_at = now() - make_interval(days => %s),
      last_downloaded_at = CASE WHEN %s::int IS NULL THEN NULL ELSE now() - make_interval(mins => %s::int) END
    WHERE id = %s
    """,
    (file_state, finished_days_ago, downloaded_minutes_ago, downloaded_minutes_ago, str(render["id"])),
  )
  return str(render["id"])


async def _task(user_id, entity_id, status="running", entity_type="clipper_source"):
  await _execute(
    "INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload, status, related_entity_type, related_entity_id) "
    "VALUES ('t', 'q', %s, %s, %s, %s, %s)",
    (user_id, Jsonb({}), status, entity_type, entity_id),
  )


def _mine(rows, *ids):
  return {str(r["id"]) for r in rows} & set(ids)


# ── Sources ──────────────────────────────────────────────────────────────────

async def test_source_expires_only_after_the_ttl_since_the_last_access(user):
  old = await _source(user, accessed_hours_ago=49)
  recent = await _source(user, accessed_hours_ago=47)
  rows = await retention.find_expirable_sources(48)
  assert _mine(rows, old, recent) == {old}


async def test_touching_a_source_restarts_its_48_hours(user):
  source = await _source(user, accessed_hours_ago=100)
  assert _mine(await retention.find_expirable_sources(48), source) == {source}
  await _real_touch_source(source)
  assert _mine(await retention.find_expirable_sources(48), source) == set()


async def test_an_active_analysis_is_never_expired(user):
  analyzing = await _source(user, status="analyzing", accessed_hours_ago=500)
  pending = await _source(user, status="pending", accessed_hours_ago=500)
  assert _mine(await retention.find_expirable_sources(48), analyzing, pending) == set()


async def test_a_source_with_an_active_task_is_never_expired(user):
  busy = await _source(user, accessed_hours_ago=500)
  await _task(user, busy, "running")
  idle = await _source(user, accessed_hours_ago=500)
  await _task(user, idle, "done")
  assert _mine(await retention.find_expirable_sources(48), busy, idle) == {idle}


async def test_a_transcription_task_on_one_of_its_moments_protects_the_source(user):
  source = await _source(user, accessed_hours_ago=500)
  moment_id = str(uuid.uuid4())
  await _execute(
    "INSERT INTO orphee_clipper_moments (id, source_id, format, category, display_title, publish_title, segments) "
    "VALUES (%s, %s, 'solo', 'funny', 't', 't', %s)", (moment_id, source, Jsonb([{"start": 0, "end": 1}])),
  )
  await _task(user, moment_id, "queued", entity_type="clipper_moment")
  assert _mine(await retention.find_expirable_sources(48), source) == set()


async def test_an_already_expired_source_is_not_listed_again(user):
  source = await _source(user, accessed_hours_ago=500, purged=True)
  assert _mine(await retention.find_expirable_sources(48), source) == set()


async def test_failed_and_cancelled_sources_expire_like_the_others(user):
  failed = await _source(user, status="failed", accessed_hours_ago=60)
  cancelled = await _source(user, status="cancelled", accessed_hours_ago=60)
  assert _mine(await retention.find_expirable_sources(48), failed, cancelled) == {failed, cancelled}


async def test_oldest_access_first_for_the_emergency_purge(user):
  a = await _source(user, accessed_hours_ago=100)
  b = await _source(user, accessed_hours_ago=300)
  c = await _source(user, accessed_hours_ago=200)
  ordered = [str(r["id"]) for r in await retention.find_expirable_sources(0) if str(r["id"]) in (a, b, c)]
  assert ordered == [b, c, a]


async def test_marking_deleted_then_restored(user):
  source = await _source(user, accessed_hours_ago=1)
  await retention.mark_source_files_deleted(source, "expired")
  row = (await _execute("SELECT * FROM orphee_clipper_sources WHERE id = %s", (source,)))[0]
  assert row["purged_at"] is not None and row["purged_reason"] == "expired"
  await retention.mark_source_files_restored(source, "/p.mp4", "/a.mp3")
  row = (await _execute("SELECT * FROM orphee_clipper_sources WHERE id = %s", (source,)))[0]
  assert row["purged_at"] is None and row["proxy_path"] == "/p.mp4" and row["audio_path"] == "/a.mp3"


async def test_only_one_request_wins_the_restore(user):
  source = await _source(user, accessed_hours_ago=1, purged=True)
  assert await retention.request_restore(source) is True
  assert await retention.request_restore(source) is False        # déjà demandée : pas de seconde tâche
  await retention.clear_restore_request(source)
  assert await retention.request_restore(source) is True


async def test_nothing_to_restore_when_the_files_are_there(user):
  source = await _source(user, accessed_hours_ago=1, purged=False)
  assert await retention.request_restore(source) is False


# ── Rendus ───────────────────────────────────────────────────────────────────

async def test_render_expires_after_30_days(user):
  old, recent = await _render(user, 31), await _render(user, 29)
  assert _mine(await retention.find_expired_renders(30, user_id=user), old, recent) == {old}


async def test_a_render_being_downloaded_is_protected(user):
  reading = await _render(user, 40, downloaded_minutes_ago=3)
  not_reading = await _render(user, 40, downloaded_minutes_ago=60)
  assert _mine(await retention.find_expired_renders(30, user_id=user), reading, not_reading) == {not_reading}


async def test_a_render_already_expired_is_not_listed_again(user):
  gone = await _render(user, 40, file_state="expired")
  assert _mine(await retention.find_expired_renders(30, user_id=user), gone) == set()


async def test_minimum_age_protects_recent_renders_from_early_purges(user):
  fresh, older = await _render(user, 0), await _render(user, 3)
  rows = await retention.find_expired_renders(0, user_id=user, only_before_age_hours=24)
  assert _mine(rows, fresh, older) == {older}


async def test_expiry_notice_three_days_before_and_only_once(user):
  soon, later, expired_notice = await _render(user, 28), await _render(user, 20), await _render(user, 28)
  rows = await retention.find_renders_to_notify(30, 3)
  assert _mine(rows, soon, later, expired_notice) == {soon, expired_notice}
  assert await retention.claim_expiry_notice(expired_notice) is True
  assert await retention.claim_expiry_notice(expired_notice) is False       # un seul mail par vidéo
  assert _mine(await retention.find_renders_to_notify(30, 3), soon, expired_notice) == {soon}


async def test_expiry_date_is_finished_at_plus_ttl(user):
  render = await _render(user, 28)
  row = next(r for r in await retention.find_renders_to_notify(30, 3) if str(r["id"]) == render)
  assert 1.9 < (row["expires_at"] - row["finished_at"]).total_seconds() / 86400 - 28 < 2.1


async def test_marking_a_render_deleted_keeps_the_row_and_the_thumbnail(user):
  render = await _render(user, 1)
  await _execute("UPDATE orphee_montage_renders SET output_path = '/o.mp4', thumbnail_path = '/t.jpg' WHERE id = %s", (render,))
  await retention.mark_render_file_deleted(render, "expired", "expired")
  row = (await _execute("SELECT * FROM orphee_montage_renders WHERE id = %s", (render,)))[0]
  assert (row["file_state"], row["file_deleted_reason"], row["output_path"], row["thumbnail_path"]) == ("expired", "expired", None, "/t.jpg")
  assert row["file_deleted_at"] is not None and row["status"] == "done"      # l'historique est intact


# ── Téléchargements simples (orphee_jobs) : mêmes règles que les rendus ──────

async def _job(user_id, age_days, **cols):
  job_id = str(uuid.uuid4())
  await _execute(
    "INSERT INTO orphee_jobs (id, user_id, title, status, file_size_bytes, finished_at) "
    "VALUES (%s, %s, 'dl', 'done', 1000, now() - make_interval(days => %s))",
    (job_id, user_id, age_days),
  )
  for column, value in cols.items():
    await _execute(f"UPDATE orphee_jobs SET {column} = %s WHERE id = %s", (value, job_id))
  return job_id


async def test_download_expires_after_30_days_like_a_render(user):
  fresh, old = await _job(user, 29), await _job(user, 31)
  ids = {str(r["id"]) for r in await retention.find_expired_jobs(30, user_id=user)}
  assert ids == {old} and fresh not in ids


async def test_a_download_being_read_is_protected_and_an_expired_one_is_not_listed_again(user):
  reading = await _job(user, 40)
  await retention.touch_job_download(reading)
  gone = await _job(user, 40, file_state="expired")
  assert await retention.find_expired_jobs(30, user_id=user) == []
  assert gone not in {str(r["id"]) for r in await retention.find_expired_jobs(0, user_id=user)}


async def test_download_notice_three_days_before_and_only_once(user):
  soon, later = await _job(user, 28), await _job(user, 10)
  rows = [r for r in await retention.find_jobs_to_notify(30, 3) if str(r["user_id"]) == user]
  assert [str(r["id"]) for r in rows] == [soon] and later not in {str(r["id"]) for r in rows}
  assert await retention.claim_job_expiry_notice(soon) is True
  assert await retention.claim_job_expiry_notice(soon) is False
  assert [r for r in await retention.find_jobs_to_notify(30, 3) if str(r["user_id"]) == user] == []


async def test_purging_a_download_keeps_the_row_and_what_is_needed_to_regenerate_it(user, storage_base):
  job_id = await _job(user, 40, source_url="https://youtu.be/x", dl_start_time="00:01:00", dl_duration=60)
  final = paths.job_final_path(user, job_id)
  os.makedirs(os.path.dirname(final))
  open(final, "wb").write(b"x" * 1000)
  result = await retention.purge_job_files(await retention.find_expired_jobs(30, user_id=user), "expired", "expired")
  assert result.freed_bytes == 1000 and not os.path.exists(final)
  row = (await _execute("SELECT * FROM orphee_jobs WHERE id = %s", (job_id,)))[0]
  assert row["file_state"] == "expired" and row["file_deleted_at"] and row["status"] == "done"
  assert (row["source_url"], row["dl_start_time"], row["dl_duration"]) == ("https://youtu.be/x", "00:01:00", 60)


async def test_the_jobs_limit_retires_the_oldest_files_but_never_deletes_a_row(user, storage_base):
  from app import job_store
  oldest, middle, newest = [await _job(user, age) for age in (30, 20, 10)]
  for job_id in (oldest, middle, newest):
    os.makedirs(os.path.dirname(paths.job_final_path(user, job_id)))
    open(paths.job_final_path(user, job_id), "wb").write(b"x")
  await job_store.db_cleanup_max_jobs(user, 2)
  rows = {str(r["id"]): r for r in await _execute("SELECT id, file_state FROM orphee_jobs WHERE user_id = %s", (user,))}
  assert len(rows) == 3 and rows[oldest]["file_state"] == "evicted" and rows[newest]["file_state"] == "available"
  assert not os.path.exists(paths.job_final_path(user, oldest)) and os.path.exists(paths.job_final_path(user, newest))
