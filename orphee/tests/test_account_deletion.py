"""Deletion of an account: everything goes at once, the general statistics stay (without any link to
the person), by one path for the owner and the administrator. Real database (migration 92)."""
import json
import os
import uuid

import pytest

from app import clipper_store
from app.account import deletion, stats_archive
from app.storage import paths
from conftest import db_execute
from test_account_lot2 import PASSWORD, _auth, _login, _source, account, client, no_delay  # noqa: F401

ARCHIVES = ("orphee_clipper_usage_archive", "orphee_clipper_verify_archive", "orphee_stats_archive")


@pytest.fixture(autouse=True)
async def clean():
  async def wipe():
    for table in ARCHIVES + ("orphee_deleted_accounts", "orphee_rate_events"):
      await db_execute(f"DELETE FROM {table}")
    await db_execute("DELETE FROM orphee_access_requests WHERE email LIKE '%%@lot2.test'")
  await wipe()
  yield
  await wipe()


@pytest.fixture
async def admin():
  name = f"adm-{uuid.uuid4().hex[:10]}"
  (row,) = await db_execute("INSERT INTO orphee_users (username, password_hash, is_admin) VALUES (%s, 'x', true) RETURNING id", (name,))
  yield {"id": str(row["id"]), "username": name}
  await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (str(row["id"]),))
  await db_execute("DELETE FROM orphee_users WHERE id = %s", (str(row["id"]),))


async def _history(user_id: str) -> None:
  """One of everything that feeds a general statistic, with personal text that must not survive."""
  source = await _source(user_id, title="TITRE SECRET", prompt_version="v-del")
  await clipper_store.db_record_success(user_id, source, 10.0, 1000, 200, 30, 0.25, 3)
  moments = []
  for status in ("verified", "verified_corrected", "verify_rejected"):
    (row,) = await db_execute(
      "INSERT INTO orphee_clipper_moments (source_id, category, display_title, publish_title, verify_status, "
      "verify_input_tokens) VALUES (%s, 'funny', 'MOMENT SECRET', 'MOMENT SECRET', %s, 11) RETURNING id", (source, status))
    moments.append(row["id"])
  await db_execute("INSERT INTO orphee_clipper_translations (content_id, language, title, input_tokens, cost_estimate) "
                   "VALUES (%s, 'es', 'TRADUCTION SECRET', 40, 0.002)", (moments[0],))
  (transcript,) = await db_execute(
    "INSERT INTO orphee_clipper_extract_transcripts (moment_id, start_seconds, end_seconds, transcribe_model, status, "
    "minutes_transcribed, cost_estimate) VALUES (%s, 0, 30, 'm', 'done', 0.5, 0.003) RETURNING id", (moments[0],))
  await db_execute("INSERT INTO orphee_clipper_extract_translations (extract_transcript_id, language, model, status, "
                   "input_tokens, cost_estimate) VALUES (%s, 'en', 'm', 'done', 70, 0.001)", (transcript["id"],))
  await db_execute("INSERT INTO orphee_jobs (user_id, status, finished_at, duration_seconds, quality) "
                   "VALUES (%s, 'done', now(), 120, '720p'), (%s, 'failed', NULL, NULL, NULL)", (user_id, user_id))
  for kind, scene in (("ranking", {"components": [{"type": "ranked_list"}], "timeline": [{"subtitles_enabled": True}]}),
                      ("compilation", {"components": [], "timeline": [{}]})):
    (row,) = await db_execute("INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) "
                              "VALUES (%s, gen_random_uuid(), 1, %s) RETURNING id", (user_id, json.dumps(scene)))
    (batch,) = await db_execute("INSERT INTO orphee_montage_batches (user_id) VALUES (%s) RETURNING id", (user_id,))
    await db_execute("INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status, finished_at, duration_seconds, "
                     "language, title) VALUES (%s, %s, %s, 'done', now(), 45, 'fr', 'RENDU SECRET')",
                     (user_id, batch["id"], row["id"]))
  await db_execute("INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload, status, started_at, finished_at) VALUES "
                   "('montage_render', 'q-test', %s, '{}', 'done', now() - interval '90 seconds', now()), "
                   "('montage_render', 'q-test', %s, '{}', 'failed', now(), now())", (user_id, user_id))


async def _global_stats() -> list:
  out = []
  for current in (False, True):
    out.append(await clipper_store.db_get_global_usage_stats(current))
    out.append(await clipper_store.db_get_verify_stats(None, current))
    out.append(await clipper_store.db_get_verify_stats_by_prompt_version(current))
  return out


async def _totals() -> dict:
  rows = await db_execute("SELECT metric, dimension, sum(value) AS v FROM orphee_stats_archive GROUP BY 1, 2")
  return {(r["metric"], r["dimension"]): float(r["v"]) for r in rows}


def _delete(client, me):
  return client.request("DELETE", "/me/account", headers=me, json={"password": PASSWORD})


async def test_the_general_statistics_are_the_same_before_and_after(client, account):
  me = _auth(_login(client, account["username"]))
  await _history(account["id"])
  before = await _global_stats()
  assert _delete(client, me).status_code == 204
  assert await _global_stats() == before
  totals = await _totals()
  assert totals[("videos", "ranking")] == 1 and totals[("videos", "compilation")] == 1 and totals[("videos", "download")] == 1
  assert totals[("video_seconds", "ranking")] == 45 and totals[("video_seconds", "download")] == 120
  assert totals[("subtitled_videos", "fr")] == 1 and totals[("downloads_by_quality", "720p")] == 1
  assert totals[("analyses_by_platform", "youtube")] == 1 and totals[("analyzed_seconds", "youtube")] == 600
  assert totals[("credits_consumed", "")] == 1
  assert totals[("tasks_done", "montage_render")] == 1 and totals[("tasks_failed", "montage_render")] == 1
  assert 89 <= totals[("task_seconds", "montage_render")] <= 91
  assert totals[("transcription_cost", "extract")] == 0.003 and totals[("transcribed_minutes", "extract")] == 0.5
  assert totals[("translation_cost", "extract")] == 0.001 and totals[("translation_tokens", "input")] == 110
  assert totals[("translation_cost", "content")] == 0.002
  assert totals[("verify_tokens", "input")] == 33


async def test_two_deletions_add_up_and_nothing_names_the_persons(client, account):
  (other,) = await db_execute("INSERT INTO orphee_users (username, password_hash) VALUES (%s, 'x') RETURNING id",
                              (f"del-{uuid.uuid4().hex[:10]}",))
  for user_id in (account["id"], str(other["id"])):
    await _history(user_id)
  before = await _global_stats()
  await deletion.delete_account(account["id"])
  await deletion.delete_account(str(other["id"]))
  assert await _global_stats() == before and (await _totals())[("videos", "ranking")] == 2
  kept = ""
  for table in ARCHIVES:
    kept += str(await db_execute(f"SELECT * FROM {table}"))
  for secret in (account["id"], str(other["id"]), account["username"], account["email"], "SECRET", "youtu.be"):
    assert secret not in kept
  proof = await db_execute("SELECT * FROM orphee_deleted_accounts ORDER BY deleted_at")
  assert [(str(r["user_id"]), r["deleted_by"]) for r in proof] == [(account["id"], "user"), (str(other["id"]), "user")]
  assert set(proof[0]) == {"user_id", "deleted_at", "deleted_by"}
  with pytest.raises(deletion.AccountNotFound):
    await deletion.delete_account(account["id"])


async def test_if_the_statistics_cannot_be_kept_nothing_is_erased(client, account, monkeypatch):
  _login(client, account["username"])
  await _history(account["id"])
  folder = paths.user_jobs_dir(account["id"])
  os.makedirs(folder, exist_ok=True)
  monkeypatch.setattr(stats_archive, "_METRICS", stats_archive._METRICS + ["SELECT * FROM table_absente"])
  with pytest.raises(Exception):
    await deletion.delete_account(account["id"])
  assert await db_execute("SELECT 1 FROM orphee_users WHERE id = %s", (account["id"],)) and os.path.isdir(folder)
  for table in ARCHIVES + ("orphee_deleted_accounts",):
    assert not await db_execute(f"SELECT 1 FROM {table}")


async def _access_request(email):
  await db_execute("INSERT INTO orphee_access_requests (email) VALUES (%s)", (email,))


async def test_what_the_database_would_keep_by_itself_is_erased_too(client, account):
  await _access_request(account["email"].upper())
  buckets = [f"{kind}:{account['id']}" for kind in deletion._ACCOUNT_BUCKETS] + ["reset-account:autre"]
  for bucket in buckets:
    await db_execute("INSERT INTO orphee_rate_events (bucket) VALUES (%s)", (bucket,))
  await deletion.delete_account(account["id"])
  assert not await db_execute("SELECT 1 FROM orphee_access_requests WHERE lower(email) = lower(%s)", (account["email"],))
  assert [r["bucket"] for r in await db_execute("SELECT bucket FROM orphee_rate_events")] == ["reset-account:autre"]


async def test_the_access_request_stays_when_another_account_uses_the_address(client, account):
  await _access_request(account["email"])
  (other,) = await db_execute("INSERT INTO orphee_users (username, password_hash, email) VALUES (%s, 'x', %s) RETURNING id",
                              (f"del-{uuid.uuid4().hex[:10]}", account["email"]))
  await deletion.delete_account(account["id"])
  assert await db_execute("SELECT 1 FROM orphee_access_requests WHERE email = %s", (account["email"],))
  await db_execute("DELETE FROM orphee_users WHERE id = %s", (other["id"],))


async def test_an_administrator_deletes_by_the_same_path_and_it_is_journaled(client, account, admin):
  await db_execute("UPDATE orphee_users SET password_hash = (SELECT password_hash FROM orphee_users WHERE id = %s) "
                   "WHERE id = %s", (account["id"], admin["id"]))
  head = _auth(_login(client, admin["username"]))
  target = f"/admin/users/{account['id']}"
  await db_execute("INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload) VALUES ('t', 'q-test', %s, '{}')", (account["id"],))
  assert client.delete(target, headers=head).json()["detail"]["code"] == "ACCOUNT_BUSY"
  await db_execute("DELETE FROM orphee_tasks WHERE user_id = %s", (account["id"],))
  await _history(account["id"])
  before = await _global_stats()
  assert client.delete(target, headers=head).status_code == 200
  assert await _global_stats() == before
  assert (await db_execute("SELECT deleted_by FROM orphee_deleted_accounts"))[0]["deleted_by"] == "admin"
  assert await db_execute("SELECT 1 FROM orphee_admin_access_log WHERE user_id = %s AND action = 'accounts.delete'", (account["id"],))
  assert client.delete(target, headers=head).status_code == 404
  assert client.delete("/admin/users/pas-un-identifiant", headers=head).status_code == 404


async def test_an_account_that_granted_credits_is_refused_whole(client, account, admin):
  await clipper_store.db_grant_bonus_credits(account["id"], admin["id"], 1, "test")   # granted BY the admin
  head = _auth(_login(client, account["username"]))
  await db_execute("UPDATE orphee_users SET is_admin = true WHERE id = %s", (account["id"],))
  answer = client.delete(f"/admin/users/{admin['id']}", headers=head)
  assert answer.json()["detail"]["code"] == "ACCOUNT_DELETION_REFUSED"
  assert await db_execute("SELECT 1 FROM orphee_users WHERE id = %s", (admin["id"],))
  assert not await db_execute("SELECT 1 FROM orphee_deleted_accounts")
  await db_execute("DELETE FROM orphee_clipper_credit_adjustments WHERE granted_by = %s", (admin["id"],))
  await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (account["id"],))


async def test_a_leftover_folder_is_removed_later_and_an_unknown_one_is_never_touched(client, account, monkeypatch):
  folder = paths.user_jobs_dir(account["id"])
  unknown = paths.user_jobs_dir(str(uuid.uuid4()))
  for each in (folder, unknown):
    os.makedirs(each, exist_ok=True)
  with monkeypatch.context() as failing:
    failing.setattr(deletion.fsops, "delete_quietly", lambda *a, **k: 0)          # the removal fails
    await deletion.delete_account(account["id"])
  assert os.path.isdir(folder)
  assert await deletion.remove_leftover_folders() == 1
  assert not os.path.exists(folder) and os.path.isdir(unknown)
  os.rmdir(unknown)
