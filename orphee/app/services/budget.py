"""Money guard: decides whether a NEW analysis (with its AI costs) may start. A running task is never
affected.

Two reasons to refuse, checked in order:
1. the billing breaker is open (credit exhausted);
2. the global daily or monthly cap is reached (REAL recorded costs of all users: detection,
   verify and Whisper)."""
from datetime import datetime, timezone

from .. import admin_settings, clipper_store, task_queue
from ..config import BUDGET_DAILY_CAP_USD, BUDGET_MONTHLY_CAP_USD, BUDGET_WARNING_RATIO
from .clipper_errors import ClipperError
from .email import send_ai_billing_alert, send_budget_cap_alert, send_budget_warning_alert

_RESOURCE_DAILY_CAP = "budget_daily_cap"
_RESOURCE_MONTHLY_CAP = "budget_monthly_cap"


async def assert_launch_allowed() -> None:
  """Raises a ClipperError if no new analysis may start now. Call it BEFORE any write (credit, queue)."""
  await assert_ai_spend_allowed()
  # MANUAL switch, apart from the automatic billing breaker: an admin can suspend analyses for any
  # reason and re-enables them the same way.
  if await admin_settings.get_effective("kill_switch_analyses", False):
    raise ClipperError(
      "PROVIDER_BILLING_EXHAUSTED",
      "Les analyses sont temporairement suspendues par l'équipe.",
      action="Réessaie plus tard.",
    )


async def assert_ai_spend_allowed() -> None:
  """Any NEW AI spending (analysis, subtitle translation) is refused while the billing breaker is open
  or a cap is reached."""
  if await clipper_store.db_is_billing_kill_switch_active():
    raise ClipperError(
      "PROVIDER_BILLING_EXHAUSTED",
      "Le service IA est temporairement suspendu (solde épuisé), en attente de réarmement par l'équipe.",
      action="Réessaie plus tard.",
    )
  cap_error = await check_budget_caps()
  if cap_error is not None:
    raise cap_error


async def effective_caps() -> tuple[float, float]:
  """(daily, monthly) caps in force: the admin settings, else the environment. 0 = no cap."""
  return (await admin_settings.get_effective("budget_daily_cap_usd", BUDGET_DAILY_CAP_USD),
          await admin_settings.get_effective("budget_monthly_cap_usd", BUDGET_MONTHLY_CAP_USD))


async def _periods() -> list[tuple[str, str, float, float]]:
  """For each capped period: (alert resource, period id, cap, spent). Periods are counted in UTC."""
  now = datetime.now(timezone.utc)
  midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
  daily_cap, monthly_cap = await effective_caps()
  periods = []
  for resource, cap, since, period_id in (
    (_RESOURCE_DAILY_CAP, daily_cap, midnight, f"{now:%Y-%m-%d}"),
    (_RESOURCE_MONTHLY_CAP, monthly_cap, midnight.replace(day=1), f"{now:%Y-%m}"),
  ):
    if cap > 0:
      periods.append((resource, period_id, cap, await clipper_store.db_get_global_cost_since(since)))
  return periods


async def check_budget_caps() -> ClipperError | None:
  """None if no cap is exceeded (0 = disabled), else the ClipperError to raise, after sending the
  deduplicated admin alert. Caps are admin settings, falling back to BUDGET_*_CAP_USD."""
  for resource, period_id, cap, spent in await _periods():
    if spent < cap:
      continue
    await _alert_once(resource, period_id, lambda: send_budget_cap_alert(resource, spent, cap))
    if resource == _RESOURCE_DAILY_CAP:
      return ClipperError(
        "BUDGET_CAP_REACHED", "Le plafond budgétaire journalier de l'IA est atteint pour aujourd'hui.",
        action="Réessaie demain.",
      )
    return ClipperError(
      "BUDGET_CAP_REACHED", "Le plafond budgétaire mensuel de l'IA est atteint pour ce mois.",
      action="Réessaie le mois prochain.",
    )
  return None


async def record_cost(source: str, usd_amount: float) -> None:
  """Writes a real AI expense, then warns the admins if it brings a period close to its cap or
  over it. The alert never fails the work that has just been paid for."""
  await clipper_store.db_log_global_cost(source, usd_amount)
  if usd_amount <= 0:
    return
  try:
    for resource, period_id, cap, spent in await _periods():
      if spent >= cap:
        await _alert_once(resource, period_id, lambda: send_budget_cap_alert(resource, spent, cap))
      elif spent >= cap * BUDGET_WARNING_RATIO:
        await _alert_once(f"{resource}_warning", period_id,
                          lambda: send_budget_warning_alert(resource, spent, cap))
  except Exception as e:
    print(f"[budget] vérification des alertes de dépense impossible : {e!r}")


async def handle_billing_exhausted(error: ClipperError) -> None:
  """No more credit, or a spending limit reached, at Gemini or OpenAI: arms the billing breaker
  (every NEW analysis is refused, see assert_launch_allowed) and mails the admins when it OPENS,
  naming the service. Only an admin closes it (POST /admin/billing-status/rearm); the next opening
  is mailed again. Shared by the analysis, the extract transcription and the translation."""
  if not await clipper_store.db_activate_billing_kill_switch(error.message):
    return
  try:
    await send_ai_billing_alert(error.provider)
  except Exception as e:
    print(f"[budget] mail d'alerte de facturation non envoyé : {e!r}")


async def _alert_once(resource: str, period_id: str, send) -> None:
  """One mail per resource and per period (a day, or a month), whatever the number of workers. A
  mail that could not be sent can be tried again at the next occasion. Never raises."""
  key = f"{resource}:{period_id}"
  try:
    if not await task_queue.claim_alert(key):
      return
    try:
      await send()
    except Exception:
      await task_queue.release_alert(key)
      raise
  except Exception as e:
    print(f"[budget] alerte {key} non envoyée : {e!r}")
