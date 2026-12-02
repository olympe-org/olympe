"""Ageing out of technical traces (6 months) and the manual deletion of an access request.
Real database. Each test creates its own rows; nothing of an account's data may be touched."""
import uuid

import pytest

from app import config, trace_retention
from app.auth import hash_password
from conftest import db_execute

pytestmark = pytest.mark.asyncio
OLD, RECENT = "now() - interval '200 days'", "now() - interval '10 days'"   # the limit is 183 days


@pytest.fixture
def client():
  from fastapi.testclient import TestClient
  from app.main import app
  return TestClient(app)


@pytest.fixture
async def user(db_user):
  yield str(db_user["id"])
  await db_execute("DELETE FROM orphee_admin_access_log WHERE user_id = %s", (str(db_user["id"]),))
  await db_execute("DELETE FROM orphee_data_export_events WHERE user_id = %s", (str(db_user["id"]),))


async def _count(table, where="true", params=()):
  return (await db_execute(f"SELECT count(*)::int AS n FROM {table} WHERE {where}", params))[0]["n"]


async def test_old_journals_go_and_recent_ones_stay(user):
  admin = str(uuid.uuid4())
  for when in (OLD, RECENT):
    await db_execute(f"INSERT INTO orphee_admin_access_log (admin_user_id, user_id, action, created_at) VALUES (%s, %s, 'videos.list', {when})", (admin, user))
    await db_execute(f"INSERT INTO orphee_data_export_events (export_id, user_id, action, created_at) VALUES (%s, %s, 'requested', {when})", (str(uuid.uuid4()), user))
    await db_execute(f"INSERT INTO orphee_youtube_search_log (user_id, query_key, created_at) VALUES (%s, 'k', {when})", (user,))
    await db_execute(f"INSERT INTO orphee_admin_settings_audit (setting_key, action, after_value, changed_by, changed_at) VALUES ('zz_trace_test', 'set', '1', %s, {when})", (admin,))
  try:
    await trace_retention.purge_traces()
    assert await _count("orphee_admin_access_log", "user_id = %s", (user,)) == 1
    assert await _count("orphee_data_export_events", "user_id = %s", (user,)) == 1
    assert await _count("orphee_youtube_search_log", "user_id = %s", (user,)) == 1
    assert await _count("orphee_admin_settings_audit", "setting_key = 'zz_trace_test'") == 1
  finally:
    await db_execute("DELETE FROM orphee_admin_settings_audit WHERE setting_key = 'zz_trace_test'")


async def test_only_closed_sessions_and_used_or_expired_links_go(user):
  # sessions: active (kept, even though created long ago), revoked long ago, revoked recently, expired long ago
  await db_execute(f"INSERT INTO orphee_sessions (user_id, created_at, expires_at) VALUES (%s, {OLD}, now() + interval '1 day')", (user,))
  await db_execute(f"INSERT INTO orphee_sessions (user_id, created_at, expires_at, revoked_at) VALUES (%s, {OLD}, now() + interval '1 day', {OLD})", (user,))
  await db_execute(f"INSERT INTO orphee_sessions (user_id, created_at, expires_at, revoked_at) VALUES (%s, {OLD}, now() + interval '1 day', {RECENT})", (user,))
  await db_execute(f"INSERT INTO orphee_sessions (user_id, created_at, expires_at) VALUES (%s, {OLD}, {OLD})", (user,))
  # links: used long ago, expired long ago, still valid
  for used, expires in ((f"{OLD}", "now() + interval '1 hour'"), ("NULL", OLD), ("NULL", "now() + interval '1 hour'")):
    await db_execute(f"INSERT INTO orphee_account_tokens (user_id, kind, token_hash, created_at, used_at, expires_at) "
                     f"VALUES (%s, 'password_reset', %s, {OLD}, {used}, {expires})", (user, uuid.uuid4().hex))
  await trace_retention.purge_traces()
  assert await _count("orphee_sessions", "user_id = %s", (user,)) == 2          # active + revoked recently
  assert await _count("orphee_account_tokens", "user_id = %s", (user,)) == 1    # the one still valid


async def test_an_access_request_that_became_an_account_stays(user):
  mail = f"{uuid.uuid4().hex[:8]}@trace.test"
  other = f"{uuid.uuid4().hex[:8]}@trace.test"
  recent = f"{uuid.uuid4().hex[:8]}@trace.test"
  await db_execute("UPDATE orphee_users SET email = %s WHERE id = %s", (mail.upper(), user))
  for address, when in ((mail, OLD), (other, OLD), (recent, RECENT)):
    await db_execute(f"INSERT INTO orphee_access_requests (email, requested_at) VALUES (%s, {when})", (address,))
  try:
    await trace_retention.purge_traces()
    left = {r["email"] for r in await db_execute("SELECT email FROM orphee_access_requests WHERE email LIKE '%%@trace.test'")}
    assert left == {mail, recent}
  finally:
    await db_execute("DELETE FROM orphee_access_requests WHERE email LIKE '%%@trace.test'")


async def test_account_data_and_the_deletion_trace_are_never_purged(user):
  await db_execute(f"UPDATE orphee_users SET created_at = {OLD} WHERE id = %s", (user,))
  await db_execute(f"INSERT INTO orphee_credit_movements (user_id, action, credits, created_at) VALUES (%s, 'bonus_grant', 5, {OLD})", (user,))
  ghost = str(uuid.uuid4())
  await db_execute(f"INSERT INTO orphee_deleted_accounts (user_id, deleted_by, deleted_at) VALUES (%s, 'user', {OLD})", (ghost,))
  try:
    await trace_retention.purge_traces()
    assert await _count("orphee_users", "id = %s", (user,)) == 1
    assert await _count("orphee_credit_movements", "user_id = %s", (user,)) == 1
    assert await _count("orphee_deleted_accounts", "user_id = %s", (ghost,)) == 1
  finally:
    await db_execute("DELETE FROM orphee_deleted_accounts WHERE user_id = %s", (ghost,))


async def test_zero_days_keeps_everything(user, monkeypatch):
  monkeypatch.setattr(config, "TRACE_RETENTION_DAYS", 0)
  await db_execute(f"INSERT INTO orphee_admin_access_log (admin_user_id, user_id, action, created_at) VALUES (%s, %s, 'videos.list', {OLD})", (str(uuid.uuid4()), user))
  assert await trace_retention.purge_traces() == {}
  assert await _count("orphee_admin_access_log", "user_id = %s", (user,)) == 1


# ── Manual deletion of an access request ─────────────────────────────────────

@pytest.fixture
async def admin_head(client):
  name = f"trace-admin-{uuid.uuid4().hex[:8]}"
  await db_execute("INSERT INTO orphee_users (username, password_hash, is_admin) VALUES (%s, %s, true)", (name, hash_password("secret-trace")))
  r = client.post("/auth/login", json={"username": name, "password": "secret-trace"})
  yield {"Authorization": f"Bearer {r.json()['access_token']}"}
  await db_execute("DELETE FROM orphee_users WHERE username = %s", (name,))


async def test_an_admin_deletes_one_access_request_at_any_time(client, admin_head, user):
  accepted = f"{uuid.uuid4().hex[:8]}@trace.test"
  await db_execute("UPDATE orphee_users SET email = %s WHERE id = %s", (accepted, user))
  await db_execute("INSERT INTO orphee_access_requests (email) VALUES (%s)", (accepted,))
  try:
    listing = client.get("/admin/access-requests?limit=200", headers=admin_head).json()["items"]
    target = next(i for i in listing if i["email"] == accepted)
    assert client.delete(f"/admin/access-requests/{target['id']}", headers=admin_head).status_code == 204
    assert await _count("orphee_access_requests", "email = %s", (accepted,)) == 0
    assert await _count("orphee_users", "id = %s", (user,)) == 1                      # the account stays
    again = client.delete(f"/admin/access-requests/{target['id']}", headers=admin_head)
    assert (again.status_code, again.json()["detail"]["code"]) == (404, "ACCESS_REQUEST_NOT_FOUND")
    assert client.delete("/admin/access-requests/pas-un-id", headers=admin_head).status_code == 404
  finally:
    await db_execute("DELETE FROM orphee_access_requests WHERE email LIKE '%%@trace.test'")


async def test_only_an_admin_deletes_an_access_request(client, db_user):
  anyone = str(uuid.uuid4())
  assert client.delete(f"/admin/access-requests/{anyone}").status_code in (401, 403)
