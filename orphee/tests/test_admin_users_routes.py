"""routers/admin.py: the account list and the account actions, on a real database. The list used
columns removed by migration 56 and always failed."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app import clipper_store
from app.auth import require_auth
from app.main import app
from conftest import db_execute


@pytest.fixture
def admin_api(db_user):
  app.dependency_overrides[require_auth] = lambda: {**db_user, "is_admin": True}
  yield TestClient(app)
  app.dependency_overrides.clear()


def _row(api, user_id):
  answer = api.get("/admin/users")
  assert answer.status_code == 200, answer.text
  (row,) = [u for u in answer.json() if u["id"] == str(user_id)]
  return row


async def test_the_list_shows_the_current_period_and_the_downloads(admin_api, db_user):
  user_id = str(db_user["id"])
  empty = _row(admin_api, user_id)
  assert empty["clipper"] == {"monthly_quota": db_user["clipper_monthly_quota"], "analyses_this_month": 0,
                              "minutes_this_month": 0, "gemini_tokens_this_month": 0, "cost_this_month": 0}
  assert empty["jobs"] == [] and empty["active_jobs"] == []

  start, end = clipper_store.current_period()
  for period, analyses in ((start, 2), (start.replace(year=start.year - 1), 9)):      # an older one is not counted
    await db_execute(
      "INSERT INTO orphee_clipper_usage (user_id, period_start, period_end, analyses_launched, analyses_succeeded, "
      "minutes_analyzed, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, cost_estimate) "
      "VALUES (%s, %s, %s, 5, %s, 12.5, 100, 20, 3, 0.25)", (user_id, period, end, analyses))
  await db_execute("INSERT INTO orphee_jobs (user_id, status, title) VALUES (%s, 'done', 'a'), (%s, 'done', 'b'), "
                   "(%s, 'pending', 'c')", (user_id, user_id, user_id))
  row = _row(admin_api, user_id)
  assert row["clipper"] == {**empty["clipper"], "analyses_this_month": 2, "minutes_this_month": 12.5,
                            "gemini_tokens_this_month": 123, "cost_this_month": 0.25}
  assert sorted(j["title"] for j in row["jobs"]) == ["a", "b"]                         # not multiplied by the join
  assert [(j["title"], j["status"]) for j in row["active_jobs"]] == [("c", "pending")]


async def test_an_account_is_created_made_admin_and_signed_out(admin_api):
  name = f"adm-route-{uuid.uuid4().hex[:8]}"
  created = admin_api.post("/admin/users", json={"username": name, "password": "mot-de-passe-long"})
  assert created.status_code == 201, created.text
  (user,) = await db_execute("SELECT * FROM orphee_users WHERE username = %s", (name,))
  try:
    assert _row(admin_api, user["id"])["is_admin"] is False
    changed = admin_api.patch(f"/admin/users/{user['id']}", json={"is_admin": True})
    assert changed.status_code == 200, changed.text
    assert _row(admin_api, user["id"])["is_admin"] is True
    assert admin_api.post(f"/admin/users/{user['id']}/revoke").status_code == 200
    (after,) = await db_execute("SELECT token_version FROM orphee_users WHERE id = %s", (user["id"],))
    assert after["token_version"] == user["token_version"] + 1
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (user["id"],))
