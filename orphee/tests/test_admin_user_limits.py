"""GET /admin/storage/users/{user_id}/limits: what really applies to an account, administrators only."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app import admin_settings, auth
from app.auth import create_token
from app.main import app
from app.storage import quota
from app.storage.settings import GB, load_policy
from conftest import db_execute


@pytest.fixture
def client(monkeypatch):
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  app.dependency_overrides.clear()
  return TestClient(app)


@pytest.fixture
async def admin():
  (row,) = await db_execute("INSERT INTO orphee_users (username, password_hash, is_admin) VALUES (%s, 'x', true) RETURNING *",
                            (f"adm-lim-{uuid.uuid4().hex[:10]}",))
  yield row
  await db_execute("DELETE FROM orphee_users WHERE id = %s", (row["id"],))


def _auth(user) -> dict:
  return {"Authorization": f"Bearer {create_token(str(user['id']), user['username'], user['token_version'])}"}


def _url(user_id) -> str:
  return f"/admin/storage/users/{user_id}/limits"


def test_a_visitor_and_a_normal_account_are_refused_even_for_their_own(client, db_user):
  visitor = client.get(_url(db_user["id"]))
  own = client.get(_url(db_user["id"]), headers=_auth(db_user))
  assert visitor.status_code == 401 and own.status_code == 403
  for answer in (visitor, own):
    assert "applied" not in answer.text and db_user["username"] not in answer.text


async def test_the_default_then_the_accounts_own_values_then_the_default_again(client, db_user, admin):
  head, user_id = _auth(admin), str(db_user["id"])
  policy = await load_policy()
  start = client.get(_url(user_id), headers=head)
  assert start.status_code == 200, start.text
  assert start.json() == {
    "user_id": user_id, "username": db_user["username"],
    "storage_quota": {"applied_bytes": policy.user_quota_bytes, "applied_gb": policy.user_quota_bytes / GB,
                      "source": "default", "default_bytes": policy.user_quota_bytes,
                      "default_gb": policy.user_quota_bytes / GB},
    "render_daily_limit": {"applied": policy.render_daily_limit, "source": "default",
                           "configured": policy.render_daily_limit, "default": policy.render_daily_limit,
                           "admin_exempt": False},
  }
  put = client.put(_url(user_id), headers=head, json={"storage_quota_gb": 5, "render_daily_limit": 7})
  assert put.status_code == 200, put.text
  own = client.get(_url(user_id), headers=head).json()
  assert (own["storage_quota"]["applied_gb"], own["storage_quota"]["source"]) == (5, "account")
  assert (own["render_daily_limit"]["applied"], own["render_daily_limit"]["source"]) == (7, "account")
  assert own["storage_quota"]["default_bytes"] == policy.user_quota_bytes

  # 0 is a value of the account (no quota, unlimited), not "no value"
  client.put(_url(user_id), headers=head, json={"storage_quota_gb": 0, "render_daily_limit": 0})
  zero = client.get(_url(user_id), headers=head).json()
  assert (zero["storage_quota"]["applied_bytes"], zero["storage_quota"]["source"]) == (0, "account")
  assert (zero["render_daily_limit"]["applied"], zero["render_daily_limit"]["source"]) == (0, "account")

  client.put(_url(user_id), headers=head, json={"reset_storage_quota": True, "reset_render_daily_limit": True})
  assert client.get(_url(user_id), headers=head).json() == start.json()


async def test_a_new_default_is_what_applies_and_matches_what_is_enforced(client, db_user, admin):
  head = _auth(admin)
  keys = ("storage_user_quota_gb", "render_daily_limit")
  try:
    for key, value in zip(keys, (9, 4)):
      changed = client.put(f"/admin/settings/{key}", headers=head, json={"value": value})
      assert changed.status_code == 200, changed.text
    body = client.get(_url(db_user["id"]), headers=head).json()
    assert (body["storage_quota"]["applied_gb"], body["storage_quota"]["default_gb"]) == (9, 9)
    assert (body["render_daily_limit"]["applied"], body["render_daily_limit"]["default"]) == (4, 4)
    policy = await load_policy()
    row = await quota.get_user(str(db_user["id"]))
    assert quota.effective_quota_bytes(row, policy) == body["storage_quota"]["applied_bytes"]
    with pytest.raises(quota.RenderLimitReached) as refused:
      await quota.assert_within_daily_limit(row, 5)
    assert refused.value.limit == body["render_daily_limit"]["applied"]
  finally:
    await db_execute("DELETE FROM orphee_admin_settings WHERE setting_key = ANY(%s)", (list(keys),))
    admin_settings._cache.clear()


async def test_an_administrators_account_has_no_daily_limit_whatever_is_set(client, admin):
  await db_execute("UPDATE orphee_users SET render_daily_limit = 2, storage_quota_bytes = %s WHERE id = %s",
                   (3 * GB, admin["id"]))
  body = client.get(_url(admin["id"]), headers=_auth(admin)).json()
  limit = body["render_daily_limit"]
  assert (limit["applied"], limit["configured"], limit["source"], limit["admin_exempt"]) == (0, 2, "account", True)
  assert body["storage_quota"]["applied_gb"] == 3                   # the quota does apply to administrators
  row = await quota.get_user(str(admin["id"]))
  await quota.assert_within_daily_limit(row, 50)                    # and the launch check agrees


@pytest.mark.parametrize("user_id", [str(uuid.uuid4()), "undefined"])
def test_an_unknown_or_malformed_account_is_not_found(client, admin, user_id):
  answer = client.get(_url(user_id), headers=_auth(admin))
  assert answer.status_code == 404 and answer.json()["detail"]["code"] == "USER_NOT_FOUND"
