"""The offers, public (no account data)."""
from fastapi import APIRouter

from .. import credit_costs, offers

router = APIRouter()


@router.get("/offers")
async def get_offers():
  """PUBLIC. The offers (Gratuit, Créateur, Pro), the top-up and the annual discount, in euro cents.
  `credits_period`: `once` (given at sign-up) or `monthly` (reset every month, no carry-over). Top-up credits
  never expire. `analysis.credits_per_minute` is the rate of the analysis (2 per minute, rounded up).
  Information only: no account is switched to an offer by this route."""
  catalogue = offers.catalogue()
  catalogue["analysis"]["credits_per_minute"] = await credit_costs.cost_of("analysis")
  return catalogue
