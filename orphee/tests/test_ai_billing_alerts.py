"""Spent credit versus rate limit, for each AI provider; the admins' mails (billing breaker, 80 % and
100 % of a cap, once per period) and the caps shown to the administrator."""
import asyncio

import httpx
import openai
import pytest
import resend
from fastapi.testclient import TestClient
from google import genai

from app import admin_settings, clipper_store
from app.auth import require_auth
from app.main import app
from app.services import budget, email, transcribe, translate
from app.services.clipper_errors import ClipperError, map_ai_error
from conftest import db_execute
from patching import patch_package
from app.services import ffmpeg
from app.services import gemini_verify


def gemini_error(code: int, message: str, status: str = "RESOURCE_EXHAUSTED"):
  return genai.errors.ClientError(code, {"error": {"code": code, "message": message, "status": status}})


def openai_error(status: int, message: str, kind: str, code=None):
  body = {"message": message, "type": kind, "code": code}
  response = httpx.Response(status, request=httpx.Request("POST", "https://example.invalid"))
  cls = openai.RateLimitError if status == 429 else openai.APIStatusError
  return cls(f"Error code: {status} - {{'error': {body}}}", response=response, body=body)


# The wording Gemini uses for an ordinary limit, with a delay that contains the digits "402".
GEMINI_RATE_LIMIT = ("You exceeded your current quota, please check your plan and billing details. "
                     "Please retry in 41.402s.")
GEMINI_CASES = [
  (gemini_error(402, "Your prepayment credits are depleted. Please go to AI Studio."), True),
  (gemini_error(429, "Your prepayment credits are depleted. Please go to AI Studio."), True),   # before September 2026
  (gemini_error(403, "Your project has an outstanding balance.", "PERMISSION_DENIED"), True),
  (gemini_error(429, GEMINI_RATE_LIMIT), False),
  (gemini_error(429, "Resource has been exhausted (e.g. check quota)."), False),
  (gemini_error(403, "Request had insufficient authentication scopes.", "PERMISSION_DENIED"), False),
  (gemini_error(503, "The model is overloaded. Request 4021.", "UNAVAILABLE"), False),
]
OPENAI_CASES = [
  (openai_error(429, "No credits left.", "insufficient_quota", "credit_balance_exhausted"), True),
  (openai_error(429, "Limit reached.", "x", "organization_spend_limit_exceeded"), True),
  (openai_error(429, "Limit reached.", "x", "project_spend_limit_exceeded"), True),
  (openai_error(429, "Limit reached.", "x", "organization_usage_limit_exceeded"), True),
  (openai_error(429, "You exceeded your current quota.", "insufficient_quota", "insufficient_quota"), True),
  (openai_error(429, "Rate limit reached for requests. Try again in 4.02s.", "requests", "rate_limit_exceeded"), False),
  (openai_error(429, "Slow down.", "rate_limit_error", "slow_down"), False),
  (openai_error(403, "You have insufficient permissions for this operation.", "invalid_request_error"), False),
]


def _check(error: ClipperError, exhausted: bool):
  assert error.is_payment_exhausted is exhausted, error.message
  assert error.code == ("PROVIDER_BILLING_EXHAUSTED" if exhausted else "AI_UNAVAILABLE")


@pytest.mark.parametrize("raised,exhausted", GEMINI_CASES)
async def test_gemini_errors_through_the_real_call_path(monkeypatch, raised, exhausted):
  def refuse(*a, **kw):
    raise raised
  monkeypatch.setattr(translate.llm_mode, "is_fake", lambda: False)
  monkeypatch.setattr(translate, "GEMINI_API_KEY", "test-key")
  monkeypatch.setattr(translate, "_generate", refuse)                     # nothing leaves the machine
  monkeypatch.setattr(translate.admin_settings, "get_effective", _value("test-model"))
  with pytest.raises(ClipperError) as caught:
    await translate.translate_texts(["salut"], "fr", "en")
  _check(caught.value, exhausted)
  _check(map_ai_error(str(raised), "Gemini"), exhausted)                  # detection and verify do this


@pytest.mark.parametrize("raised,exhausted", OPENAI_CASES)
async def test_openai_errors_through_the_real_call_path(monkeypatch, tmp_path, raised, exhausted):
  def refuse(*a, **kw):
    raise raised
  monkeypatch.setattr(transcribe, "_call_openai", refuse)
  with pytest.raises(ClipperError) as caught:
    await transcribe._transcribe_chunk(str(tmp_path / "a.mp3"), 0.0)
  _check(caught.value, exhausted)
  assert caught.value.provider == ("OpenAI" if exhausted else None)


def _value(value):
  async def f(*a, **kw):
    return value
  return f


# ── Real database ───────────────────────────────────────────────────────────

@pytest.fixture
async def money(db_user, monkeypatch):
  """Clean global state, two caps set by an administrator, and the mails that would leave."""
  async def reset():
    await db_execute("UPDATE orphee_metrics SET billing_kill_switch_active = FALSE, billing_kill_switch_reason = NULL, "
                     "billing_kill_switch_opened_at = NULL")
    await db_execute("DELETE FROM orphee_global_cost_log")
    await db_execute("DELETE FROM orphee_circuit_breaker_state WHERE resource_name LIKE 'budget%%'")
    for key in ("budget_daily_cap_usd", "budget_monthly_cap_usd"):
      await db_execute("DELETE FROM orphee_admin_settings WHERE setting_key = %s", (key,))
      await db_execute("DELETE FROM orphee_admin_settings_audit WHERE setting_key = %s", (key,))
      admin_settings._cache_invalidate(key)
  await reset()
  sent = []
  patch_package(monkeypatch, email, "RESEND_API_KEY", "test-key")
  patch_package(monkeypatch, email, "_get_admin_emails", _value(["admin@example.invalid"]))
  monkeypatch.setattr(resend.Emails, "send", lambda message: sent.append(message))

  async def caps(daily, monthly):
    await admin_settings.set_value("budget_daily_cap_usd", daily, str(db_user["id"]))
    await admin_settings.set_value("budget_monthly_cap_usd", monthly, str(db_user["id"]))
  yield type("Money", (), {"sent": sent, "caps": staticmethod(caps), "user": db_user})
  await reset()


def _subjects(money) -> list[str]:
  return [message["subject"] for message in money.sent]


async def test_one_warning_at_80_percent_then_one_mail_at_the_cap(money):
  await money.caps(10, 0)
  await budget.record_cost("gemini_whisper", 7.9)
  assert money.sent == []
  await budget.record_cost("gemini_whisper", 0.1)                        # exactly 80 %
  await budget.record_cost("verify", 0.5)
  assert _subjects(money) == ["⚠️ Budget IA du jour : 80 % atteints"]
  assert "8,00 $ sur 10 $" in money.sent[0]["html"]
  await budget.record_cost("verify", 2)
  assert _subjects(money)[1:] == ["🚨 Budget IA du jour atteint : analyses refusées"]
  assert "10,50 $ sur 10 $" in money.sent[1]["html"]                      # the real spending, past the cap
  for _ in range(3):                                                     # refused launches add nothing
    assert (await budget.check_budget_caps()).code == "BUDGET_CAP_REACHED"
  assert len(money.sent) == 2


async def test_day_and_month_are_warned_separately_and_a_new_period_again(money):
  await money.caps(10, 20)
  await budget.record_cost("gemini_whisper", 8.5)
  assert _subjects(money) == ["⚠️ Budget IA du jour : 85 % atteints"]
  await db_execute("UPDATE orphee_global_cost_log SET occurred_at = date_trunc('month', now() AT TIME ZONE 'UTC') "
                   "AT TIME ZONE 'UTC'")
  await db_execute("DELETE FROM orphee_circuit_breaker_state WHERE resource_name LIKE 'budget%%'")
  money.sent.clear()
  await budget.record_cost("gemini_whisper", 8.5)                        # 17 $ in the month
  assert "⚠️ Budget IA du mois : 85 % atteints" in _subjects(money)
  # yesterday's claim does not silence today
  await db_execute("INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES ('budget_daily_cap_warning:2000-01-01') "
                   "ON CONFLICT DO NOTHING")
  assert await budget.task_queue.claim_alert("budget_daily_cap_warning:2000-01-02") is True


async def test_going_past_the_cap_at_once_sends_the_cap_mail_only(money):
  await money.caps(10, 0)
  await budget.record_cost("gemini_whisper", 25)
  assert _subjects(money) == ["🚨 Budget IA du jour atteint : analyses refusées"]


async def test_workers_recording_together_send_one_warning(money):
  await money.caps(10, 0)
  await asyncio.gather(*(budget.record_cost("verify", 1.7) for _ in range(5)))   # 8.5 $
  assert len(money.sent) == 1


async def test_a_mail_that_fails_breaks_nothing_and_is_tried_again(money, monkeypatch):
  await money.caps(10, 0)

  def down(message):
    raise RuntimeError("mail service down")
  monkeypatch.setattr(resend.Emails, "send", down)
  await budget.record_cost("gemini_whisper", 9)                          # no exception: the work is paid
  monkeypatch.setattr(resend.Emails, "send", lambda message: money.sent.append(message))
  await budget.record_cost("verify", 0.1)
  assert len(money.sent) == 1


async def test_billing_status_shows_the_caps_set_in_the_admin(money):
  await money.caps(5, 0)
  await db_execute("INSERT INTO orphee_global_cost_log (source, usd_amount) VALUES ('verify', 6)")
  app.dependency_overrides[require_auth] = lambda: {**money.user, "is_admin": True}
  try:
    body = TestClient(app).get("/admin/clipper/billing-status").json()
  finally:
    app.dependency_overrides.clear()
  assert body["budget"] == {"daily_cap_usd": 5, "spent_today_usd": 6.0, "monthly_cap_usd": None, "spent_month_usd": 6.0}


@pytest.mark.parametrize("provider,company,usage", [
  ("OpenAI", "OpenAI", "transcription"), ("Gemini", "Gemini", "détection"),
  ("Gemini (verify)", "Gemini", "vérification"), ("Gemini (traduction)", "Gemini", "traduction"),
])
async def test_the_breaker_mails_once_per_opening_and_names_the_provider(money, provider, company, usage):
  error = ClipperError("PROVIDER_BILLING_EXHAUSTED", f"Solde {provider} épuisé.", is_payment_exhausted=True,
                       provider=provider)
  await asyncio.gather(*(budget.handle_billing_exhausted(error) for _ in range(4)))
  await budget.handle_billing_exhausted(error)
  assert len(money.sent) == 1
  mail = money.sent[0]["subject"] + money.sent[0]["html"]
  assert company in mail and usage in mail and "402" not in mail
  assert ("Gemini" if company == "OpenAI" else "OpenAI") not in mail
  await clipper_store.db_rearm_billing_kill_switch(str(money.user["id"]))
  await budget.handle_billing_exhausted(error)
  assert len(money.sent) == 2                                            # a new opening is mailed again


async def test_the_verify_step_stays_optional_but_arms_the_breaker(monkeypatch, tmp_path):
  from app.services import clipper_pipeline
  armed = []

  async def refuse(*a, **kw):
    raise map_ai_error(str(gemini_error(402, "Your prepayment credits are depleted.")), "Gemini (verify)")
  monkeypatch.setattr(ffmpeg, "extract_verify_clip", _value(None))
  monkeypatch.setattr(gemini_verify, "verify_content", refuse)
  monkeypatch.setattr(budget, "handle_billing_exhausted", lambda e: armed.append(e.provider) or _value(None)())
  content = {"segments": [{"start": 0, "end": 5}], "display_title": "t", "publish_title": "t"}
  result = await clipper_pipeline._verify_one_content("s1", "x.mp4", str(tmp_path), 0, content, None, None)
  assert result[0] == "unverified" and armed == ["Gemini (verify)"]
