from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import clipper_store, task_queue
from ..services import budget
from .admin import require_admin

router = APIRouter()


class GrantCreditsRequest(BaseModel):
  bonus_delta: int
  reason: str


def _period_flag(period: str) -> bool:
  if period not in ("current", "all"):
    raise HTTPException(status_code=400, detail="period doit être 'current' ou 'all'.")
  return period == "current"


@router.get("/users/{user_id}/stats")
async def get_user_stats(
  user_id: str,
  period: str = Query("current"),
  _: dict = Depends(require_admin),
):
  """Full view of one account, tokens and costs included, which user routes never expose."""
  current_only = _period_flag(period)
  credits = await clipper_store.db_get_quota_and_remaining(user_id)
  stats = await clipper_store.db_get_usage_stats(user_id, current_only)
  verify = await clipper_store.db_get_verify_stats(user_id, current_only)

  averages = {
    "cost_per_analysis": (stats["cost_estimate"] / stats["analyses_succeeded"]) if stats["analyses_succeeded"] else None,
    "cost_per_clip":     (stats["cost_estimate"] / stats["clips_generated"]) if stats["clips_generated"] else None,
    "selection_rate":    (stats["contents_selected"] / stats["contents_proposed"]) if stats["contents_proposed"] else None,
  }

  return {
    "period": period,
    "credits": {
      "quota": credits["quota"],
      "bonus_balance": credits["bonus"],
      "bonus_consumed_this_period": stats["bonus_consumed"],
      "remaining": credits["remaining"],
    },
    "analyses": {
      "launched":  stats["analyses_launched"],
      "succeeded": stats["analyses_succeeded"],
      "failed":    stats["analyses_failed"],
      "empty":     stats["analyses_empty"],
    },
    "minutes_analyzed":  stats["minutes_analyzed"],
    "contents": {
      "proposed":  stats["contents_proposed"],
      "selected":  stats["contents_selected"],
    },
    "clips_generated": stats["clips_generated"],
    "gemini_tokens": {
      "input":    stats["gemini_input_tokens"],
      "output":   stats["gemini_output_tokens"],
      "thinking": stats["gemini_thinking_tokens"],
    },
    "cost_estimate": stats["cost_estimate"],
    "averages": averages,
    # verify rejection and correction rates are computed live (see db_get_verify_stats).
    "verify": verify,
  }


@router.get("/users/{user_id}/sources")
async def list_user_sources(
  user_id: str,
  limit: int = Query(20, ge=1, le=100),
  offset: int = Query(0, ge=0),
  _: dict = Depends(require_admin),
):
  """An account's latest analyses; details through GET /clipper/sources/{id}."""
  sources = await clipper_store.db_list_sources_for_user(user_id, limit, offset)
  return [
    {
      "source_id":    str(s["id"]),
      "url":          s["url"],
      "title":        s["title"],
      "status":       s["status"],
      "created_at":   s["created_at"],
      "analyzed_minutes": (
        round((float(s["requested_end_seconds"]) - float(s["requested_start_seconds"])) / 60, 2)
        if s.get("requested_start_seconds") is not None and s.get("requested_end_seconds") is not None
        else None
      ),
      "prompt_version": s["prompt_version"],
      "gemini_model":   s["gemini_model"],
      "gemini_tokens": (
        (s.get("gemini_input_tokens") or 0) + (s.get("gemini_output_tokens") or 0) + (s.get("gemini_thinking_tokens") or 0)
      ),
      "cost_estimate":  float(s["cost_estimate"]) if s.get("cost_estimate") is not None else None,
      "error_code":     s["error_code"],
    }
    for s in sources
  ]


@router.get("/stats")
async def get_global_stats(
  period: str = Query("current"),
  limit: int = Query(20, ge=1, le=100),
  _: dict = Depends(require_admin),
):
  """Totals over all accounts and ranking by cost."""
  current_only = _period_flag(period)
  stats = await clipper_store.db_get_global_usage_stats(current_only)
  ranking = await clipper_store.db_rank_users_by_cost(current_only, limit)
  verify = await clipper_store.db_get_verify_stats(None, current_only)
  verify_by_prompt_version = await clipper_store.db_get_verify_stats_by_prompt_version(current_only)

  return {
    "period": period,
    "analyses": {
      "launched":  stats["analyses_launched"],
      "succeeded": stats["analyses_succeeded"],
      "failed":    stats["analyses_failed"],
      "empty":     stats["analyses_empty"],
    },
    "minutes_analyzed": stats["minutes_analyzed"],
    "contents": {
      "proposed": stats["contents_proposed"],
      "selected": stats["contents_selected"],
    },
    "clips_generated": stats["clips_generated"],
    "gemini_tokens": {
      "input":    stats["gemini_input_tokens"],
      "output":   stats["gemini_output_tokens"],
      "thinking": stats["gemini_thinking_tokens"],
    },
    "cost_estimate_total": stats["cost_estimate"],
    "ranking_by_cost": ranking,
    "verify": verify,
    "verify_by_prompt_version": verify_by_prompt_version,
  }


@router.patch("/users/{user_id}/credits")
async def grant_credits(
  user_id: str,
  body: GrantCreditsRequest,
  admin: dict = Depends(require_admin),
):
  """Adjusts the bonus balance (either way), logged with its reason and author in the same transaction."""
  try:
    new_balance = await clipper_store.db_grant_bonus_credits(
      user_id, str(admin["id"]), body.bonus_delta, body.reason,
    )
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  return {"user_id": user_id, "bonus_balance": new_balance}


@router.get("/users/{user_id}/credits/history")
async def get_credits_history(user_id: str, _: dict = Depends(require_admin)):
  adjustments = await clipper_store.db_list_credit_adjustments(user_id)
  return [
    {
      "id":          str(a["id"]),
      "delta":       a["delta"],
      "reason":      a["reason"],
      "granted_by":  str(a["granted_by"]),
      "created_at":  a["created_at"],
    }
    for a in adjustments
  ]


# ── Money and incidents: admin only, never exposed to user routes ─────────────

@router.get("/billing-status")
async def get_billing_status(_: dict = Depends(require_admin)):
  """Billing breaker state and real spending against the caps (0 = disabled): what an admin needs to
  diagnose a suspended AI service or refused analyses."""
  kill_switch = await clipper_store.db_get_billing_kill_switch_state()

  now = datetime.now(timezone.utc)
  since_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
  since_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
  spent_today = await clipper_store.db_get_global_cost_since(since_today)
  spent_month = await clipper_store.db_get_global_cost_since(since_month)

  daily_cap, monthly_cap = await budget.effective_caps()   # the ones a launch is checked against
  pi_breaker = await task_queue.get_circuit_breaker_state(task_queue.RESOURCE_PI_DOWNLOAD)

  return {
    "billing_kill_switch": {
      "active":     bool(kill_switch.get("billing_kill_switch_active")),
      "reason":     kill_switch.get("billing_kill_switch_reason"),
      "opened_at":  kill_switch.get("billing_kill_switch_opened_at"),
      "rearmed_by": str(kill_switch["billing_kill_switch_rearmed_by"]) if kill_switch.get("billing_kill_switch_rearmed_by") else None,
      "rearmed_at": kill_switch.get("billing_kill_switch_rearmed_at"),
    },
    "budget": {
      "daily_cap_usd":    daily_cap or None,
      "spent_today_usd":  round(spent_today, 4),
      "monthly_cap_usd":  monthly_cap or None,
      "spent_month_usd":  round(spent_month, 4),
    },
    "pi_circuit_breaker": pi_breaker,
  }


@router.post("/billing-status/rearm")
async def rearm_billing_kill_switch(admin: dict = Depends(require_admin)):
  """Closes the billing breaker. Never automatic: only this admin action allows new analyses again after
  credit ran out."""
  await clipper_store.db_rearm_billing_kill_switch(str(admin["id"]))
  return {"active": False}


@router.get("/sources/{source_id}/extract-transcripts")
async def list_extract_transcripts(source_id: str, _: dict = Depends(require_admin)):
  """Whisper transcripts of selected extracts, with costs. Admin only."""
  rows = await clipper_store.db_get_extract_transcripts_for_source(source_id)
  return [
    {
      "id":                  str(r["id"]),
      "moment_id":           str(r["moment_id"]),
      "start_seconds":       float(r["start_seconds"]),
      "end_seconds":         float(r["end_seconds"]),
      "subtitle_language":   r["subtitle_language"],
      "transcribe_model":    r["transcribe_model"],
      "status":              r["status"],
      "minutes_transcribed": float(r["minutes_transcribed"]) if r["minutes_transcribed"] is not None else None,
      "cost_estimate":       float(r["cost_estimate"]) if r["cost_estimate"] is not None else None,
      "error":               r["error"],
      "error_code":          r["error_code"],
      "created_at":          r["created_at"],
      "finished_at":         r["finished_at"],
    }
    for r in rows
  ]
