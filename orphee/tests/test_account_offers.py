"""Offers attached to accounts (admin), the once-only free credits, and the storage overage rule:
warning, then the OLDEST videos (pinned included) go once the delay is over. Real database."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import account_offer, config
from app.auth import hash_password
from app.main import app
from app.services import email
from app.storage import overage, quota
from app.storage.settings import GB, load_policy
from conftest import db_execute
from test_videos_api import _ago, _render

pytestmark = pytest.mark.asyncio


@pytest.fixture
def client():
  return TestClient(app)


@pytest.fixture
async def admin_head(client):
  name = f"offer-admin-{uuid.uuid4().hex[:8]}"
  (row,) = await db_execute("INSERT INTO orphee_users (username, password_hash, is_admin) VALUES (%s, %s, true) RETURNING id",
                            (name, hash_password("secret-offer")))
  r = client.post("/auth/login", json={"username": name, "password": "secret-offer"})
  yield {"Authorization": f"Bearer {r.json()['access_token']}"}, str(row["id"])
  await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (str(row["id"]),))
  await db_execute("DELETE FROM orphee_users WHERE id = %s", (str(row["id"]),))


@pytest.fixture
async def account(db_user):
  yield db_user
  await db_execute("DELETE FROM orphee_admin_access_log WHERE user_id = %s", (str(db_user["id"]),))


def _put(client, head, user_id, offer):
  return client.put(f"/admin/users/{user_id}/offer", json={"offer": offer}, headers=head[0])


async def _row(user_id):
  return (await db_execute("SELECT * FROM orphee_users WHERE id = %s", (user_id,)))[0]


async def test_an_account_is_free_until_attached_then_gets_the_limits_of_its_offer(client, admin_head, account):
  uid = str(account["id"])
  assert client.get(f"/admin/users/{uid}/offer", headers=admin_head[0]).json() == {"offer": "free"}
  assert _put(client, admin_head, uid, "creator").status_code == 204
  assert client.get(f"/admin/users/{uid}/offer", headers=admin_head[0]).json() == {"offer": "creator"}
  row, policy = await _row(uid), await load_policy()
  assert row["clipper_monthly_quota"] == 400
  assert quota.effective_quota_bytes(row, policy) == 5 * GB and quota.effective_daily_limit(row, policy) == 20
  assert await db_execute("SELECT 1 FROM orphee_admin_access_log WHERE user_id = %s AND action = 'offer.set:creator'", (uid,))
  _put(client, admin_head, uid, "pro")
  row = await _row(uid)
  assert (row["clipper_monthly_quota"], quota.effective_quota_bytes(row, policy), quota.effective_daily_limit(row, policy)) == (1100, 15 * GB, 0)


async def test_the_accounts_own_adjustment_stays_above_its_offer(client, admin_head, account):
  uid = str(account["id"])
  await db_execute("UPDATE orphee_users SET storage_quota_bytes = %s, render_daily_limit = 7 WHERE id = %s", (3 * GB, uid))
  _put(client, admin_head, uid, "pro")
  row, policy = await _row(uid), await load_policy()
  assert quota.effective_quota_bytes(row, policy) == 3 * GB and quota.effective_daily_limit(row, policy) == 7
  await db_execute("UPDATE orphee_users SET storage_quota_bytes = NULL WHERE id = %s", (uid,))
  assert quota.effective_quota_bytes(await _row(uid), policy) == 15 * GB      # reset: the offer, not the global value


async def test_the_free_credits_are_given_once_only(client, admin_head, account):
  uid = str(account["id"])
  _put(client, admin_head, uid, "free")
  assert (await _row(uid))["clipper_bonus_credits"] == 60 and (await _row(uid))["clipper_monthly_quota"] == 0
  _put(client, admin_head, uid, "creator")
  _put(client, admin_head, uid, "free")
  _put(client, admin_head, uid, "free")
  assert (await _row(uid))["clipper_bonus_credits"] == 60


async def test_errors_and_access(client, admin_head, account):
  uid = str(account["id"])
  assert _put(client, admin_head, uid, "gold").status_code == 422
  assert _put(client, admin_head, str(uuid.uuid4()), "pro").status_code == 404
  assert _put(client, admin_head, "pas-un-id", "pro").status_code == 404
  assert client.get(f"/admin/users/{uuid.uuid4()}/offer", headers=admin_head[0]).status_code == 404
  assert client.put(f"/admin/users/{uid}/offer", json={"offer": "pro"}).status_code in (401, 403)


# ── Storage overage ──────────────────────────────────────────────────────────

async def _three_videos(user):
  """4.5 GB in three videos: the oldest is pinned. Returns their ids, oldest first."""
  return [await _render(user, title=t, size=int(1.5 * GB), finished=_ago(days=d), pinned=p)
          for t, d, p in (("vieux", 30, True), ("milieu", 20, False), ("récent", 10, False))]


async def _available(ids):
  rows = await db_execute("SELECT id, file_state FROM orphee_montage_renders WHERE id = ANY(%s)", (ids,))
  return {str(r["id"]): r["file_state"] == "available" for r in rows}


async def test_lowering_the_offer_warns_then_removes_the_oldest_including_pinned_and_stops_under_the_limit(client, admin_head, account, monkeypatch):
  uid, sent = str(account["id"]), []
  async def notice(user_id, over, limit, when):
    sent.append((user_id, over, limit, when))
  monkeypatch.setattr(email, "send_storage_overage_notice", notice)
  ids = await _three_videos(account)
  await db_execute("UPDATE orphee_users SET offer = 'creator' WHERE id = %s", (uid,))      # 5 GB: 4.5 GB fit

  _put(client, admin_head, uid, "free")                                                    # 2 GB: 2.5 GB too many
  assert len(sent) == 1 and sent[0][1] == int(2.5 * GB) and sent[0][2] == 2 * GB
  assert all((await _available(ids)).values())                                             # warned, nothing removed yet
  assert (await _row(uid))["storage_over_since"] is not None

  assert await overage.enforce_due() == 0                                                  # delay not over
  await db_execute("UPDATE orphee_users SET storage_over_since = now() - interval '8 days' WHERE id = %s", (uid,))
  assert await overage.enforce_due() == 2
  state = await _available(ids)
  assert [state[i] for i in ids] == [False, False, True]                                   # oldest first, pinned too, stop under 2 GB
  assert (await _row(uid))["storage_over_since"] is None


async def test_going_back_under_the_limit_cancels_the_removal(client, admin_head, account, monkeypatch):
  uid = str(account["id"])
  async def notice(*a):
    pass
  monkeypatch.setattr(email, "send_storage_overage_notice", notice)
  ids = await _three_videos(account)
  await db_execute("UPDATE orphee_users SET offer = 'creator' WHERE id = %s", (uid,))
  _put(client, admin_head, uid, "free")
  _put(client, admin_head, uid, "pro")                                                     # back up: the mark goes
  assert (await _row(uid))["storage_over_since"] is None
  assert await overage.enforce_due() == 0 and all((await _available(ids)).values())


async def test_without_a_delay_the_removal_is_immediate(client, admin_head, account, monkeypatch):
  uid = str(account["id"])
  monkeypatch.setattr(config, "STORAGE_OVERAGE_GRACE_DAYS", 0)
  ids = await _three_videos(account)
  await db_execute("UPDATE orphee_users SET offer = 'creator' WHERE id = %s", (uid,))
  _put(client, admin_head, uid, "free")
  assert [v for v in (await _available(ids)).values()].count(True) == 1


async def test_a_quota_reduced_by_hand_follows_the_same_rule(client, admin_head, account, monkeypatch):
  uid, sent = str(account["id"]), []
  async def notice(user_id, over, limit, when):
    sent.append(over)
  monkeypatch.setattr(email, "send_storage_overage_notice", notice)
  await _three_videos(account)
  r = client.put(f"/admin/storage/users/{uid}/limits", json={"storage_quota_gb": 3}, headers=admin_head[0])
  assert r.status_code == 200 and r.json()["over_quota"]["over_bytes"] == int(1.5 * GB) and sent == [int(1.5 * GB)]


async def test_the_user_sees_the_date_from_which_videos_go(account, api):
  await db_execute("UPDATE orphee_users SET storage_over_since = now() WHERE id = %s", (str(account["id"]),))
  account["storage_over_since"] = datetime.now(timezone.utc)
  body = api.get("/montage/storage").json()
  assert body["over_quota_since"] is not None and body["eviction_at"] is not None


def test_the_warning_mail_names_the_excess_the_date_and_pinned_videos():
  from test_mail_design import _seen
  mail = email.overage_mail(int(2.5 * GB), 2 * GB, datetime(2026, 12, 10, tzinfo=timezone.utc))
  seen = _seen(mail)
  assert "y compris les épinglées" in seen and "2,5" in seen and "retirées" in mail.subject
