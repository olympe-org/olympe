"""Analysis credits per minute (credit_costs.py, clipper_store/credits.py, GET /clipper/costs/analysis, GET /offers).
Real database (migration 96): each test creates its own account, deleted at the end."""
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import clipper_store, credit_costs, offers
from app.auth import require_auth
from app.routers import clipper as clipper_router, credit_costs as costs_router, offers as offers_router
from conftest import db_execute
from patching import patch_package


# ── The price: one function ──────────────────────────────────────────────────

@pytest.mark.parametrize("seconds,minutes,credits", [
  (1, 1, 2), (59.9, 1, 2), (60, 1, 2), (60.4, 2, 4), (61, 2, 4), (34 * 60, 34, 68), (34 * 60 + 1, 35, 70), (3600, 60, 120),
])
def test_two_credits_per_started_minute(seconds, minutes, credits):
  assert credit_costs.analysis_minutes(seconds) == minutes
  assert credit_costs.analysis_credits(seconds, 2) == credits


def test_nothing_to_analyse_costs_nothing():
  assert credit_costs.analysis_credits(0, 2) == 0


def test_the_range_asked_counts_else_the_whole_video():
  assert credit_costs.analysis_seconds(100.0, 700.0, 5000) == 600
  assert credit_costs.analysis_seconds(None, None, 5000) == 5000
  assert credit_costs.analysis_seconds(None, None, None) is None


def test_the_default_rate_is_two_credits_per_minute():
  assert credit_costs.defaults()["analysis"] == 2


# ── The quote ────────────────────────────────────────────────────────────────

@pytest.fixture
def quote_client(monkeypatch):
  async def effective(key, fallback, as_of=None):
    return fallback
  from app import admin_settings
  monkeypatch.setattr(admin_settings, "get_effective", effective)
  app = FastAPI()
  app.include_router(costs_router.router, prefix="/clipper")
  app.include_router(offers_router.router)
  return TestClient(app)


def test_the_quote_gives_the_price_that_the_launch_will_fix(quote_client):
  body = quote_client.get("/clipper/costs/analysis", params={"seconds": 34 * 60}).json()
  assert body == {"seconds": 2040.0, "minutes": 34, "credits_per_minute": 2, "credits": 68}


def test_the_quote_refuses_what_an_analysis_cannot_take(quote_client):
  too_long = quote_client.get("/clipper/costs/analysis", params={"seconds": 3601})
  assert too_long.status_code == 400 and too_long.json()["detail"]["code"] == "VIDEO_TOO_LONG"
  assert too_long.json()["detail"]["max_seconds"] == 3600
  assert quote_client.get("/clipper/costs/analysis", params={"seconds": 0}).status_code == 422
  assert quote_client.get("/clipper/costs/analysis").status_code == 422


def test_the_costs_table_announces_a_price_per_minute(quote_client):
  analysis = quote_client.get("/clipper/costs").json()["actions"]["analysis"]
  assert (analysis["credits"], analysis["per"], analysis["charged"]) == (2, "minute", True)


# ── The offers ───────────────────────────────────────────────────────────────

def test_the_offers_are_the_ones_decided(quote_client):
  body = quote_client.get("/offers").json()
  by_id = {o["id"]: o for o in body["offers"]}
  assert [o["id"] for o in body["offers"]] == ["free", "creator", "pro"]
  assert (by_id["free"]["price_monthly_cents"], by_id["free"]["credits"], by_id["free"]["credits_period"],
          by_id["free"]["storage_gb"], by_id["free"]["renders_per_day"]) == (0, 60, "once", 2, 3)
  assert (by_id["creator"]["price_monthly_cents"], by_id["creator"]["credits"], by_id["creator"]["credits_period"],
          by_id["creator"]["storage_gb"], by_id["creator"]["renders_per_day"]) == (2500, 400, "monthly", 5, 20)
  assert (by_id["pro"]["price_monthly_cents"], by_id["pro"]["credits"], by_id["pro"]["storage_gb"],
          by_id["pro"]["renders_per_day"]) == (5000, 1100, 15, None)
  assert body["topup"] == {"id": "topup", "price_cents": 1500, "credits": 200, "credits_expire": False}
  assert body["currency"] == "EUR" and body["annual_discount_percent"] == 15
  assert body["analysis"] == {"credits_per_minute": 2, "rounding": "minute_up", "max_seconds": 3600}


def test_the_annual_prices_are_15_percent_off_twelve_months():
  assert offers.annual_price_cents(2500) == 25500 and offers.annual_price_cents(5000) == 51000
  by_id = {o["id"]: o for o in offers.catalogue()["offers"]}
  assert by_id["creator"]["price_annual_per_month_cents"] == 2125 and by_id["pro"]["price_annual_per_month_cents"] == 4250
  assert by_id["free"]["price_annual_cents"] is None


def test_the_offers_hold_no_account_data(quote_client):
  dumped = quote_client.get("/offers").text.lower()
  for forbidden in ("user", "email", "token"):
    assert forbidden not in dumped


# ── The debit and the launch check, on a real database ───────────────────────

@pytest.fixture
async def account(db_user):
  await db_execute("UPDATE orphee_users SET clipper_monthly_quota = 0, clipper_bonus_credits = 0 WHERE id = %s", (db_user["id"],))
  yield db_user
  await db_execute("DELETE FROM orphee_clipper_usage WHERE user_id = %s", (db_user["id"],))


async def _source(user, credits=None):
  source_id = str(uuid.uuid4())
  await db_execute(
    "INSERT INTO orphee_clipper_sources (id, user_id, url, platform, status, requested_start_seconds, "
    "requested_end_seconds, analysis_credits) VALUES (%s, %s, 'https://www.youtube.com/watch?v=x', 'youtube', "
    "'analyzing', 0, 600, %s)", (source_id, user["id"], credits))
  return source_id


async def _grant(user, quota=0, bonus=0):
  await db_execute("UPDATE orphee_users SET clipper_monthly_quota = %s, clipper_bonus_credits = %s WHERE id = %s",
                   (quota, bonus, user["id"]))


async def _debit(user, source, credits):
  await clipper_store.db_record_success(str(user["id"]), source, 10.0, 0, 0, 0, 0.0, 1, credits=credits)


async def _balance(user):
  return (await clipper_store.db_get_quota_and_remaining(str(user["id"])))


async def test_an_analysis_debits_its_price_from_the_quota_first(account):
  await _grant(account, quota=100, bonus=50)
  await _debit(account, await _source(account, 20), 20)
  balance = await _balance(account)
  assert (balance["remaining"], balance["bonus"], balance["credits_consumed"]) == (130, 50, 20)


async def test_one_analysis_takes_from_the_quota_then_the_bonus(account):
  await _grant(account, quota=30, bonus=50)
  await _debit(account, await _source(account, 20), 20)               # 20 of the 30 left
  await _debit(account, await _source(account, 20), 20)               # 10 from the quota, 10 from the bonus
  balance = await _balance(account)
  assert (balance["remaining"], balance["bonus"], balance["credits_consumed"]) == (40, 40, 40)
  rows = await db_execute("SELECT credits, balance_after FROM orphee_credit_movements WHERE user_id = %s ORDER BY created_at",
                          (account["id"],))
  assert [(r["credits"], r["balance_after"]) for r in rows] == [(-20, 60), (-20, 40)]
  (usage,) = await db_execute("SELECT bonus_consumed FROM orphee_clipper_usage WHERE user_id = %s", (account["id"],))
  assert usage["bonus_consumed"] == 10


async def test_a_second_execution_never_debits_again(account):
  await _grant(account, quota=100)
  source = await _source(account, 20)
  await _debit(account, source, 20)
  await _debit(account, source, 20)
  assert (await _balance(account))["remaining"] == 80


async def test_a_bonus_that_ran_short_is_only_taken_as_far_as_it_goes(account):
  await _grant(account, quota=0, bonus=5)
  await _debit(account, await _source(account, 20), 20)
  balance = await _balance(account)
  assert (balance["bonus"], balance["remaining"]) == (0, 0)


async def test_an_old_source_without_a_stored_price_costs_one_credit(account):
  await _grant(account, quota=10)
  await _debit(account, await _source(account, None), 1)
  assert (await _balance(account))["remaining"] == 9


@pytest.fixture
def launch(account, monkeypatch):
  """POST /clipper/sources on this account, the platform and the queue replaced."""
  from app import task_queue
  from app.services import yt_dlp
  info = {"title": "T", "duration": 3000, "thumbnail": None, "channel_id": None, "channel_name": None,
          "webpage_url": "https://www.youtube.com/watch?v=x", "audio_tracks": [], "is_live": False}
  seen = {"queued": 0}

  async def read(url, apply_proxy=True):
    return info

  async def enqueue(*a, **kw):
    seen["queued"] += 1
    return str(uuid.uuid4())

  async def no_budget_problem():
    return None

  monkeypatch.setattr(yt_dlp, "get_source_info", read)
  monkeypatch.setattr(task_queue, "enqueue_task", enqueue)
  patch_package(monkeypatch, clipper_router.budget, "assert_launch_allowed", no_budget_problem)
  app = FastAPI()
  app.include_router(clipper_router.router, prefix="/clipper")
  app.dependency_overrides[require_auth] = lambda: {**account, "features": ["clipper"]}
  client = TestClient(app)
  client.seen = seen
  return client


def _post(client, **body):
  return client.post("/clipper/sources", json={"url": "https://www.youtube.com/watch?v=x", **body})


async def test_a_launch_fixes_the_price_of_the_range_asked(account, launch):
  await _grant(account, quota=0, bonus=200)
  response = _post(launch, start=0.0, end=34 * 60.0)
  assert response.status_code == 201
  (row,) = await db_execute("SELECT analysis_credits FROM orphee_clipper_sources WHERE user_id = %s", (account["id"],))
  assert row["analysis_credits"] == 68


async def test_a_launch_without_range_is_priced_on_the_whole_video(account, launch):
  await _grant(account, bonus=200)
  assert _post(launch).status_code == 201
  (row,) = await db_execute("SELECT analysis_credits FROM orphee_clipper_sources WHERE user_id = %s", (account["id"],))
  assert row["analysis_credits"] == 100                               # 3000 s = 50 minutes


async def test_not_enough_credits_is_refused_with_the_cost_and_the_balance(account, launch):
  await _grant(account, quota=0, bonus=67)
  response = _post(launch, start=0.0, end=34 * 60.0)
  detail = response.json()["detail"]
  assert response.status_code == 402
  assert (detail["code"], detail["cost"], detail["balance"]) == ("INSUFFICIENT_CREDITS", 68, 67)
  assert detail["message"] and detail["action"]
  assert launch.seen["queued"] == 0
  assert not await db_execute("SELECT 1 FROM orphee_clipper_sources WHERE user_id = %s", (account["id"],))


async def test_exactly_enough_credits_is_accepted(account, launch):
  await _grant(account, quota=60, bonus=8)                            # quota and bonus add up to 68
  assert _post(launch, start=0.0, end=34 * 60.0).status_code == 201


async def test_a_refused_launch_debits_nothing_and_a_failed_analysis_neither(account, launch):
  await _grant(account, bonus=10)
  assert _post(launch, start=0.0, end=34 * 60.0).status_code == 402
  assert (await _balance(account))["remaining"] == 10
