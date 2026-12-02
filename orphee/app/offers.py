"""The offers and what they include, published by `GET /offers` so that the front hard-codes nothing.

The catalogue lives in code. The 01/12 decision: prices, credits, storage and renders per day. An administrator
attaches an account to an offer (`PUT /admin/users/{id}/offer`, app/account_offer.py); nothing subscribes
or pays yet (payment is not built). Money is
in euro CENTS, storage in GB, credits in credits (credit_costs.py)."""
from typing import Optional

from .config import CLIPPER_MAX_ANALYSIS_SECONDS

ANNUAL_DISCOUNT_PERCENT = 15
FREE, CREATOR, PRO = "free", "creator", "pro"

# id, name, monthly price (cents), credits, storage (GB), renders per day (None = unlimited)
_PLANS = (
  (FREE, "Gratuit", 0, 60, 2, 3),
  (CREATOR, "Créateur", 2500, 400, 5, 20),
  (PRO, "Pro", 5000, 1100, 15, None),
)
TOPUP_PRICE_CENTS, TOPUP_CREDITS = 1500, 200


def annual_price_cents(monthly_cents: int) -> int:
  """12 months with the annual discount: 25 € -> 255 €."""
  return monthly_cents * 12 * (100 - ANNUAL_DISCOUNT_PERCENT) // 100


def _offer(plan_id: str, name: str, monthly: int, credits: int, storage_gb: int, renders: Optional[int]) -> dict:
  paid = monthly > 0
  return {
    "id": plan_id, "name": name,
    "price_monthly_cents": monthly,
    "price_annual_cents": annual_price_cents(monthly) if paid else None,
    "price_annual_per_month_cents": annual_price_cents(monthly) / 12 if paid else None,   # 255 € -> 21,25 €
    "credits": credits,
    # once: given at sign-up, never renewed. monthly: reset to this amount every month, no carry-over.
    "credits_period": "monthly" if paid else "once",
    "storage_gb": storage_gb,
    "renders_per_day": renders,
  }


def plan(plan_id: str) -> Optional[dict]:
  """What an offer gives an account, in the units the account columns use; None for an unknown offer.
  `monthly_credits` is 0 for the free offer: its credits are given once (`once_credits`)."""
  for pid, _name, monthly, credits, storage_gb, renders in _PLANS:
    if pid == plan_id:
      paid = monthly > 0
      return {"id": pid, "storage_bytes": storage_gb * 1024 ** 3, "renders_per_day": renders,   # None = unlimited
              "monthly_credits": credits if paid else 0, "once_credits": 0 if paid else credits}
  return None


def catalogue() -> dict:
  return {
    "currency": "EUR",
    "offers": [_offer(*plan) for plan in _PLANS],
    "topup": {"id": "topup", "price_cents": TOPUP_PRICE_CENTS, "credits": TOPUP_CREDITS, "credits_expire": False},
    "annual_discount_percent": ANNUAL_DISCOUNT_PERCENT,
    "analysis": {"credits_per_minute": None, "rounding": "minute_up", "max_seconds": CLIPPER_MAX_ANALYSIS_SECONDS},
  }
