"""The revenue is for administrators only: GET /metrics is public and does not give it."""
import re

import pytest
from fastapi.testclient import TestClient

from app.auth import create_token
from app.main import app
from conftest import db_execute

TOTALS = {"total_videos_created", "total_duration_seconds", "total_clips_used"}


@pytest.fixture
async def revenue(db_user):
  """A recognisable amount, put back afterwards."""
  (before,) = await db_execute("SELECT money_earned FROM orphee_metrics LIMIT 1")
  await db_execute("UPDATE orphee_metrics SET money_earned = 8765.43")
  yield db_user
  await db_execute("UPDATE orphee_metrics SET money_earned = %s", (before["money_earned"],))


@pytest.fixture
def client():
  app.dependency_overrides.clear()
  return TestClient(app)


def _signed_in(user) -> dict:
  return {"Authorization": f"Bearer {create_token(str(user['id']), user['username'], user['token_version'])}"}


def test_the_public_totals_never_give_the_revenue(client, revenue):
  for headers in ({}, _signed_in(revenue)):
    answer = client.get("/metrics", headers=headers)
    assert answer.status_code == 200 and set(answer.json()) == TOTALS


async def test_only_an_administrator_reads_the_revenue(client, revenue, monkeypatch):
  from app import auth
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  visitor = client.get("/admin/metrics")
  account = client.get("/admin/metrics", headers=_signed_in(revenue))
  assert visitor.status_code == 401 and account.status_code == 403
  assert "8765" not in visitor.text + account.text
  await db_execute("UPDATE orphee_users SET is_admin = true WHERE id = %s", (str(revenue["id"]),))
  admin = client.get("/admin/metrics", headers=_signed_in(revenue))
  assert admin.status_code == 200 and set(admin.json()) == TOTALS | {"money_earned"}
  assert float(admin.json()["money_earned"]) == 8765.43
  assert {k: admin.json()[k] for k in TOTALS} == client.get("/metrics").json()


async def test_no_public_get_route_gives_the_revenue(client, revenue):
  """Every GET reachable without signing in, its path filled with a value that matches nothing."""
  from test_access_isolation import PUBLIC, ROUTES
  tried = []
  for key, kind in ROUTES.items():
    method, path = key.split(" ", 1)
    if method != "GET" or kind != PUBLIC or path == "/jobs/preview":      # preview calls the network
      continue
    answer = client.get(re.sub(r"\{[a-z_]+\}", "inconnu", path))
    assert b"money_earned" not in answer.content and b"8765.43" not in answer.content, path
    tried.append(path)
  assert {"/metrics", "/status", "/clipper/costs"} <= set(tried)


async def test_a_revenue_never_entered_is_null_not_zero(client, revenue):
  await db_execute("UPDATE orphee_users SET is_admin = true WHERE id = %s", (str(revenue["id"]),))
  await db_execute("UPDATE orphee_metrics SET money_earned = NULL")
  assert client.get("/admin/metrics", headers=_signed_in(revenue)).json()["money_earned"] is None
  client.patch("/admin/metrics", json={"money_earned": 0}, headers=_signed_in(revenue))
  assert client.get("/admin/metrics", headers=_signed_in(revenue)).json()["money_earned"] is not None
