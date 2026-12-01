"""The credit cost of each action, before launching it (docs/projects.md)."""
from typing import Optional

from fastapi import APIRouter, Query

from .. import credit_costs
from ..config import CLIPPER_MAX_ANALYSIS_SECONDS
from ..http_errors import api_error

router = APIRouter()


@router.get("/costs")
async def get_costs(
  clips: Optional[int] = Query(None, ge=0, le=200, description="Number of clips in a render, to price it"),
  subtitled_clips: Optional[int] = Query(None, ge=0, le=200, description="How many of them have subtitles"),
):
  """PUBLIC (no account data in the answer). The credit cost of each action: `actions.{analysis, render, subtitles_per_clip, download}` =
  `{credits, label, per, charged}`. `charged: false` means the action debits no credit today.

  With `clips` (and `subtitled_clips`), `render_quote` prices one specific render. Read from the admin
  settings: the front never hard-codes a cost."""
  return await credit_costs.table_view(clips, subtitled_clips)


@router.get("/costs/analysis")
async def get_analysis_cost(
  seconds: float = Query(..., gt=0, description="Duration to analyse: the passage asked, else the whole video"),
):
  """PUBLIC. The price of analysing `seconds` of video, BEFORE launching: `{seconds, minutes, credits_per_minute,
  credits}`. It is the very function that fixes the price at launch and sets the debit, so the cost shown is the
  cost charged. `400 VIDEO_TOO_LONG` past the longest analysis (`max_seconds`)."""
  if seconds > CLIPPER_MAX_ANALYSIS_SECONDS:
    raise api_error(400, "VIDEO_TOO_LONG", f"Une analyse dure {CLIPPER_MAX_ANALYSIS_SECONDS // 60} minutes au plus.",
                    max_seconds=CLIPPER_MAX_ANALYSIS_SECONDS)
  return await credit_costs.analysis_quote(seconds)
