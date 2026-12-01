"""Lot 2, account: access requests, login, passwords, e-mail, devices, deletion, credits, statistics,
preferences. Real database (migration 86); mails are captured, nothing leaves the machine."""
import html
import os
import re
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import auth, clipper_store, config
from app.account import credits, emails
from app.auth import hash_password
from app.main import app
from app.services import email as email_service
from app.storage import paths
from conftest import db_execute

PASSWORD = "ancien-mot-de-passe"


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  from app.routers import auth as auth_router
  monkeypatch.setattr(auth_router, "_FAIL_DELAY", 0)


@pytest.fixture(autouse=True)
async def clean_public_tables():
  yield
  try:
    await db_execute("DELETE FROM orphee_rate_events")
    await db_execute("DELETE FROM orphee_access_requests WHERE email LIKE '%@lot2.test'")
  except Exception:
    pass


@pytest.fixture
def mails(monkeypatch):
  sent = []

  async def capture(to, mail):
    link = html.unescape(re.search(r'href="([^"]*\?token=[^"]*)"', mail.html).group(1))
    sent.append({"to": to, "subject": mail.subject, "link": link})

  monkeypatch.setattr(emails, "_send", capture)
  return sent


@pytest.fixture
async def account(db_user):
  """A real account with a known password and a unique address; and a client WITHOUT any override."""
  address = f"{db_user['username']}@lot2.test"
  await db_execute("UPDATE orphee_users SET password_hash = %s, email = %s WHERE id = %s",
                   (hash_password(PASSWORD), address, str(db_user["id"])))
  return {"id": str(db_user["id"]), "username": db_user["username"], "email": address}


@pytest.fixture
def client():
  app.dependency_overrides.clear()
  return TestClient(app)


def _login(client, who, password=PASSWORD, agent="Navigateur A"):
  return client.post("/auth/login", json={"username": who, "password": password}, headers={"user-agent": agent})


def _auth(response):
  return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _token(mail) -> str:
  return mail["link"].split("token=")[1]


# ── Access requests ──────────────────────────────────────────────────────────

def test_access_request_once_per_address_with_catalogue_errors(client):
  address = f"{uuid.uuid4().hex[:8]}@lot2.test"
  created = client.post("/access-requests", json={"email": address, "link": "https://youtube.com/@x"})
  assert created.status_code == 201 and created.json()["email"] == address and created.json()["requested_at"]
  again = client.post("/access-requests", json={"email": address.upper()})
  assert (again.status_code, again.json()["detail"]["code"]) == (409, "ACCESS_ALREADY_REQUESTED")
  bad = client.post("/access-requests", json={"email": "pas une adresse"})
  assert (bad.status_code, bad.json()["detail"]["code"]) == (422, "ACCESS_EMAIL_INVALID")


def test_access_requests_are_rate_limited_and_listed_for_admins_only(client, monkeypatch, account):
  monkeypatch.setattr(config, "ACCESS_REQUEST_LIMIT_PER_HOUR", 2)
  codes = [client.post("/access-requests", json={"email": f"{i}-{uuid.uuid4().hex[:6]}@lot2.test"}).status_code
           for i in range(3)]
  assert codes == [201, 201, 429]
  token = _auth(_login(client, account["username"]))
  assert client.get("/admin/access-requests", headers=token).status_code == 403


# ── Login and devices ────────────────────────────────────────────────────────

def test_login_accepts_the_address_and_answers_with_the_real_identifier(client, account):
  by_name = _login(client, account["username"])
  by_mail = _login(client, account["email"].upper())
  assert by_name.status_code == by_mail.status_code == 200
  assert by_mail.json()["username"] == account["username"]
  assert _login(client, account["email"], "faux").status_code == 401


async def test_an_address_shared_by_two_accounts_cannot_log_in(client, account):
  other = str(uuid.uuid4())
  await db_execute("INSERT INTO orphee_users (id, username, password_hash, email) VALUES (%s, %s, %s, %s)",
                   (other, f"jumeau-{other[:8]}", hash_password(PASSWORD), account["email"]))
  try:
    assert _login(client, account["email"]).status_code == 401
    assert _login(client, account["username"]).status_code == 200
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (other,))


def test_devices_are_listed_and_signed_out_one_by_one_or_all(client, account):
  first, second = _login(client, account["username"]), _login(client, account["username"], agent="Telephone")
  listing = client.get("/me/sessions", headers=_auth(first)).json()
  assert listing["current_listed"] and len(listing["items"]) == 2
  assert [i["user_agent"] for i in listing["items"] if i["current"]] == ["Navigateur A"]
  other = next(i for i in listing["items"] if not i["current"])
  assert client.delete(f"/me/sessions/{other['id']}", headers=_auth(first)).status_code == 204
  assert client.get("/me/profile", headers=_auth(second)).status_code == 401
  assert client.get("/me/profile", headers=_auth(first)).status_code == 200
  assert client.delete(f"/me/sessions/{other['id']}", headers=_auth(first)).json()["detail"]["code"] == "SESSION_NOT_FOUND"
  assert client.delete("/me/sessions", headers=_auth(first)).status_code == 204
  assert client.get("/me/profile", headers=_auth(first)).status_code == 401


async def test_a_session_of_another_account_cannot_be_closed(client, account):
  mine = _auth(_login(client, account["username"]))
  other = str(uuid.uuid4())
  await db_execute("INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x')", (other, f"autre-{other[:8]}"))
  try:
    (row,) = await db_execute(
      "INSERT INTO orphee_sessions (user_id, expires_at) VALUES (%s, now() + interval '1 hour') RETURNING id", (other,))
    assert client.delete(f"/me/sessions/{row['id']}", headers=mine).status_code == 404
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (other,))


def test_a_token_from_before_sessions_stays_valid(client, account):
  token = auth.create_token(account["id"], account["username"], 0)
  headers = {"Authorization": f"Bearer {token}"}
  assert client.get("/me/profile", headers=headers).status_code == 200
  assert client.get("/me/sessions", headers=headers).json()["current_listed"] is False


# ── Password and e-mail ──────────────────────────────────────────────────────

def test_changing_the_password_signs_the_others_out_and_keeps_this_device(client, account):
  here, there = _login(client, account["username"]), _login(client, account["username"])
  wrong = client.post("/me/password", headers=_auth(here), json={"current_password": "faux", "new_password": "x" * 12})
  assert (wrong.status_code, wrong.json()["detail"]["code"]) == (403, "PASSWORD_INCORRECT")
  weak = client.post("/me/password", headers=_auth(here), json={"current_password": PASSWORD, "new_password": "court"})
  assert weak.json()["detail"]["code"] == "PASSWORD_TOO_WEAK"
  assert client.get("/me/profile", headers=_auth(here)).json()["password_changed_at"] is None       # unknown, not invented
  done = client.post("/me/password", headers=_auth(here),
                     json={"current_password": PASSWORD, "new_password": "nouveau-mot-de-passe"})
  assert done.status_code == 200
  assert client.get("/me/profile", headers=_auth(there)).status_code == 401
  assert client.get("/me/profile", headers=_auth(done)).json()["password_changed_at"]
  assert _login(client, account["username"], "nouveau-mot-de-passe").status_code == 200


def test_forgotten_password_same_answer_and_single_use_link(client, account, mails):
  known = client.post("/auth/password/forgot", json={"email": account["email"]})
  unknown = client.post("/auth/password/forgot", json={"email": "personne@lot2.test"})
  assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
  assert [m["to"] for m in mails] == [account["email"]]
  assert mails[0]["link"].startswith(f"{config.APP_URL}/reset-password?token=")
  session = _auth(_login(client, account["username"]))
  body = {"token": _token(mails[0]), "new_password": "tout-nouveau-secret"}
  assert client.post("/auth/password/reset", json=body).status_code == 200
  reused = client.post("/auth/password/reset", json=body)
  assert (reused.status_code, reused.json()["detail"]["code"]) == (404, "ACCOUNT_LINK_INVALID")
  assert client.get("/me/profile", headers=session).status_code == 401
  assert _login(client, account["username"], "tout-nouveau-secret").status_code == 200


async def test_an_expired_or_replaced_link_is_refused(client, account, mails):
  client.post("/auth/password/forgot", json={"email": account["email"]})
  client.post("/auth/password/forgot", json={"email": account["email"]})
  assert client.post("/auth/password/reset", json={"token": _token(mails[0]), "new_password": "x" * 12}).status_code == 404
  await db_execute("UPDATE orphee_account_tokens SET expires_at = now() - interval '1 second' WHERE user_id = %s", (account["id"],))
  assert client.post("/auth/password/reset", json={"token": _token(mails[1]), "new_password": "x" * 12}).status_code == 404


def test_the_address_changes_only_once_confirmed_and_the_display_name_is_separate(client, account, mails):
  me = _auth(_login(client, account["username"]))
  new = f"neuf-{uuid.uuid4().hex[:6]}@lot2.test"
  assert client.post("/me/email", headers=me, json={"email": new, "password": PASSWORD}).status_code == 202
  assert client.get("/me/profile", headers=me).json()["email"] == account["email"] and mails[0]["to"] == new
  assert client.post("/auth/email/confirm", json={"token": _token(mails[0])}).status_code == 200
  assert client.get("/me/profile", headers=me).json()["email"] == new
  named = client.patch("/me/profile", headers=me, json={"display_name": "  Ma   Chaîne  "}).json()
  assert named["display_name"] == "Ma Chaîne" and named["username"] == account["username"]
  assert client.patch("/me/profile", headers=me, json={"display_name": ""}).json()["display_name"] is None


def test_data_export_is_requested_once(client, account):
  me = _auth(_login(client, account["username"]))
  assert client.get("/me/data-export", headers=me).json() == {"request": None}
  body = {"password": PASSWORD}
  assert client.post("/me/data-export", headers=me, json=body).json()["request"]["status"] == "queued"
  assert client.post("/me/data-export", headers=me, json=body).json()["detail"]["code"] == "DATA_EXPORT_ALREADY_REQUESTED"


# ── Deletion ─────────────────────────────────────────────────────────────────

async def test_deleting_the_account_needs_the_password_and_removes_rows_and_files(client, account):
  me = _auth(_login(client, account["username"]))
  folder = paths.user_jobs_dir(account["id"])
  os.makedirs(os.path.join(folder, str(uuid.uuid4())))
  refused = client.request("DELETE", "/me/account", headers=me, json={"password": "faux"})
  assert refused.json()["detail"]["code"] == "PASSWORD_INCORRECT" and os.path.isdir(folder)
  await db_execute("INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload) VALUES ('t', 'q-test', %s, '{}')", (account["id"],))
  busy = client.request("DELETE", "/me/account", headers=me, json={"password": PASSWORD})
  assert busy.json()["detail"]["code"] == "ACCOUNT_BUSY"
  await db_execute("DELETE FROM orphee_tasks WHERE user_id = %s", (account["id"],))
  assert client.request("DELETE", "/me/account", headers=me, json={"password": PASSWORD}).status_code == 204
  assert not await db_execute("SELECT 1 FROM orphee_users WHERE id = %s", (account["id"],))
  assert not await db_execute("SELECT 1 FROM orphee_sessions WHERE user_id = %s", (account["id"],))
  assert not os.path.exists(folder)


async def test_an_admin_account_is_not_deleted_from_this_page(client, account):
  await db_execute("UPDATE orphee_users SET is_admin = true WHERE id = %s", (account["id"],))
  me = _auth(_login(client, account["username"]))
  answer = client.request("DELETE", "/me/account", headers=me, json={"password": PASSWORD})
  assert answer.json()["detail"]["code"] == "ACCOUNT_DELETION_REFUSED"


# ── Credits ──────────────────────────────────────────────────────────────────

async def _source(user_id, **columns):
  values = {"user_id": user_id, "url": "https://youtu.be/x", "platform": "youtube", "status": "analyzed",
            "title": "=SOMME(A1)", "requested_start_seconds": 0, "requested_end_seconds": 600, **columns}
  names = ", ".join(values)
  (row,) = await db_execute(f"INSERT INTO orphee_clipper_sources ({names}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id",
                            tuple(values.values()))
  return str(row["id"])


async def test_every_credit_change_is_recorded_with_the_balance_after_and_exported(client, account):
  await db_execute("UPDATE orphee_users SET clipper_monthly_quota = 2 WHERE id = %s", (account["id"],))
  await clipper_store.db_grant_bonus_credits(account["id"], account["id"], 5, "test")
  source = await _source(account["id"])
  for _ in range(2):                                  # a retried task never records twice
    await clipper_store.db_record_success(account["id"], source, 10.0, 0, 0, 0, 0.0, 1)
  me = _auth(_login(client, account["username"]))
  history = client.get("/me/credits/history?limit=10", headers=me).json()
  assert history["total"] == 2
  assert [(i["action"], i["credits"], i["balance_after"]) for i in history["items"]] == [("analysis", -1, 6), ("bonus_grant", 5, 7)]
  assert (await clipper_store.db_get_quota_and_remaining(account["id"]))["remaining"] == 6
  export = client.get("/me/credits/history.csv", headers=me)
  assert export.headers["content-type"].startswith("text/csv") and export.text.startswith("﻿\"Date\";")
  assert "\"'=SOMME(A1)\"" in export.text and '"-1";"6"' in export.text


def test_an_unknown_balance_is_null_and_empty_in_the_csv():
  row = {"id": "x", "action": "analysis", "credits": -1, "balance_after": None, "source_title": None,
         "created_at": datetime(2026, 1, 2, tzinfo=timezone.utc)}
  assert credits.movement_view(row)["balance_after"] is None
  assert credits.to_csv([row]).splitlines()[1].endswith('"-1";""')


# ── Statistics ───────────────────────────────────────────────────────────────

async def test_statistics_are_counted_from_the_stored_rows_and_periods_apply(client, account):
  me = _auth(_login(client, account["username"]))
  empty = client.get("/me/stats", headers=me).json()
  assert empty["videos_created"] == {"total": 0, "pinned": 0}
  assert empty["clips_duration"] == {"total_seconds": 0, "average_seconds": None}       # no average over nothing
  user = account["id"]
  source = await _source(user)
  await db_execute("INSERT INTO orphee_jobs (user_id, status, finished_at, file_size_bytes, pinned_at) VALUES "
                   "(%s, 'done', now(), 100, now()), (%s, 'done', now() - interval '60 days', 50, NULL), (%s, 'failed', NULL, 9, NULL)",
                   (user, user, user))
  for ranking in (True, False):
    (scene_row,) = await db_execute(
      "INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) VALUES (%s, gen_random_uuid(), 1, %s) RETURNING id",
      (user, '{"components": [{"type": "ranked_list"}], "timeline": [{}]}' if ranking else '{"components": [], "timeline": [{}]}'))
    (batch,) = await db_execute("INSERT INTO orphee_montage_batches (user_id) VALUES (%s) RETURNING id", (user,))
    await db_execute("INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status, finished_at, file_size_bytes) "
                     "VALUES (%s, %s, %s, 'done', now(), 1000)", (user, batch["id"], scene_row["id"]))
  body = client.get("/me/stats?period=all", headers=me).json()
  assert body["videos_created"] == {"total": 4, "pinned": 1}
  assert body["montages"] == {"total": 2, "compilations": 1, "rankings": 1}
  assert body["downloads"] == {"total": 2} and body["analyses"] == {"count": 1, "analyzed_seconds": 600.0}
  assert body["storage"] == {"clips_bytes": 0, "montages_bytes": 2000, "downloads_bytes": 150}
  assert client.get("/me/stats?period=30d", headers=me).json()["downloads"] == {"total": 1}
  activity = client.get("/me/stats/activity?days=7", headers=me).json()
  assert len(activity["series"]) == 7 and activity["series"][-1]["montages"] == 2 and activity["series"][-1]["downloads"] == 1
  assert client.get("/me/stats/activity?days=14", headers=me).status_code == 422
  assert source


# ── Preferences and mails ────────────────────────────────────────────────────

async def test_preferences_are_saved_and_the_mails_follow_them(client, account, monkeypatch):
  me = _auth(_login(client, account["username"]))
  defaults = client.get("/me/settings", headers=me).json()
  assert defaults["notifications"] == {"task": True, "browser": True, "expiry": True, "news": False}
  assert defaults["subtitle_language"] is None and defaults["accent_color"] is None
  saved = client.patch("/me/settings", headers=me, json={
    "theme": "auto", "subtitle_language": "en", "accent_color": "pink", "notifications": {"task": False}}).json()
  assert (saved["theme"], saved["subtitle_language"], saved["accent_color"]) == ("auto", "en", "pink")
  assert saved["notifications"] == {"task": False, "browser": True, "expiry": True, "news": False}
  assert client.patch("/me/settings", headers=me, json={"accent_color": "vert"}).status_code == 422
  assert await email_service._recipient(account["id"], "task") is None
  assert await email_service._recipient(account["id"], "expiry") == account["email"]
  client.patch("/me/settings", headers=me, json={"notifications": {"task": True, "expiry": False}})
  assert await email_service._recipient(account["id"], "task") == account["email"]
  assert await email_service._recipient(account["id"], "expiry") is None


# ── Repeated wrong passwords ─────────────────────────────────────────────────

async def _age_attempts(seconds):
  await db_execute("UPDATE orphee_rate_events SET created_at = created_at - make_interval(secs => %s)", (seconds,))


async def test_five_wrong_passwords_pause_that_account_for_three_minutes(client, account):
  for typed in [account["username"]] * 3 + [account["email"]] * 2:      # both names, one counter
    assert _login(client, typed, "faux").status_code == 401
  blocked = _login(client, account["username"])                         # even the right password waits
  detail = blocked.json()["detail"]
  assert blocked.status_code == 429 and detail["code"] == "LOGIN_TEMPORARILY_BLOCKED"
  assert 170 <= detail["retry_after_seconds"] <= 180 and blocked.headers["retry-after"] == str(detail["retry_after_seconds"])
  await _age_attempts(120)                                              # trying again does not extend the pause
  assert _login(client, account["username"], "faux").json()["detail"]["retry_after_seconds"] <= 60
  await _age_attempts(61)
  for _ in range(4):                                                    # a new series of five
    assert _login(client, account["username"], "faux").status_code == 401
  assert _login(client, account["username"]).status_code == 200


def test_a_success_resets_the_count_and_other_accounts_and_addresses_are_not_paused(client, account):
  for _ in range(2):
    for _ in range(4):
      assert _login(client, account["username"], "faux").status_code == 401
    assert _login(client, account["username"]).status_code == 200
  for _ in range(5):
    _login(client, account["username"], "faux")
  assert _login(client, account["username"]).status_code == 429
  assert _login(client, "personne-inconnue", "faux").status_code == 401
  async def from_another_address(scope, receive, send):
    await app({**scope, "client": ("203.0.113.9", 4000)}, receive, send)

  elsewhere = TestClient(from_another_address)
  assert _login(elsewhere, account["username"]).status_code == 200


def test_an_unknown_name_is_paused_the_same_way(client, account):
  answers = [_login(client, "personne-inconnue", "faux").status_code for _ in range(6)]
  assert answers == [401] * 5 + [429]


async def test_attempts_sent_together_do_not_all_pass():
  import asyncio

  from app.account import store
  results = await asyncio.gather(*[store.take_login_attempt("login:test-parallele") for _ in range(20)])
  assert sum(r is None for r in results) == 5
