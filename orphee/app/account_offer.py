"""The offer an account is attached to (set by an administrator; nothing is paid yet).

An offer gives: a storage quota and a render limit per day (read by app/storage/quota.py, BELOW the account's
own adjustments, which keep priority), and the monthly credits (`clipper_monthly_quota`, written here).
The free offer's 60 credits are given ONCE (`free_credits_granted_at`): going back to it never gives them again."""
from typing import Optional

from . import offers, pg
from .clipper_store import credits

FREE = offers.FREE


def current(user: dict) -> str:
  """`free` for an account never attached to an offer (its limits are then the global ones)."""
  return user.get("offer") or FREE


async def apply(user_id: str, offer: str, admin_id: str) -> Optional[dict]:
  """Attaches the account to `offer`. None when the account does not exist; ValueError for an unknown offer.
  Returns {"offer", "free_credits_given"}."""
  plan = offers.plan(offer)
  if plan is None:
    raise ValueError(offer)
  row = await pg.fetch_one(
    "UPDATE orphee_users SET offer = %s, offer_changed_at = now(), clipper_monthly_quota = %s WHERE id = %s RETURNING id",
    (offer, plan["monthly_credits"], user_id))
  if row is None:
    return None
  given = 0
  if plan["once_credits"]:
    # Claimed first, so that two clicks never give the credits twice; given back on failure.
    claimed = await pg.fetch_one(
      "UPDATE orphee_users SET free_credits_granted_at = now() WHERE id = %s AND free_credits_granted_at IS NULL RETURNING id",
      (user_id,))
    if claimed:
      try:
        await credits.db_grant_bonus_credits(user_id, admin_id, plan["once_credits"], "Offre gratuite : crédits offerts une seule fois")
        given = plan["once_credits"]
      except Exception:
        await pg.fetch_one("UPDATE orphee_users SET free_credits_granted_at = NULL WHERE id = %s RETURNING id", (user_id,))
        raise
  return {"offer": offer, "free_credits_given": given}
