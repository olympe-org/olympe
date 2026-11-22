"""The credit cost of each action, before launching it (orphee/docs/projects.md, "Coûts en crédits")."""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from .. import credit_costs
from ..auth import require_auth

router = APIRouter()


@router.get("/costs")
async def get_costs(
  clips: Optional[int] = Query(None, ge=0, le=200, description="Number of clips in a render, to price it"),
  subtitled_clips: Optional[int] = Query(None, ge=0, le=200, description="How many of them have subtitles"),
  user: dict = Depends(require_auth),
):
  """The credit cost of each action: `actions.{analysis, render, subtitles_per_clip, download}` =
  `{credits, label, per, charged}`. `charged: false` means the action debits no credit today.

  With `clips` (and `subtitled_clips`), `render_quote` prices one specific render. Read from the admin
  settings: the front never hard-codes a cost."""
  return await credit_costs.table_view(clips, subtitled_clips)
