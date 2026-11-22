"""The signed-in user's settings: default watermark and theme (orphee/docs/projects.md, "Réglages de l'utilisateur")."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from .. import user_settings
from ..auth import require_auth

router = APIRouter()


class PatchSettingsRequest(BaseModel):
  model_config = ConfigDict(extra="forbid")

  # Missing: unchanged. An object: changes the fields it names. null: goes back to the account's @.
  watermark: Optional[user_settings.WatermarkPatch] = None
  theme: Optional[Literal["dark", "light"]] = None


@router.get("/settings")
async def get_my_settings(user: dict = Depends(require_auth)):
  """`{watermark: {text, color, opacity_pct, customized}, theme, updated_at}`.

  With no saved setting: the watermark is the account's @ (`customized: false`) and the theme `dark`."""
  return await user_settings.get_settings(user)


@router.patch("/settings")
async def patch_my_settings(body: PatchSettingsRequest, user: dict = Depends(require_auth)):
  """Partial, idempotent save. The saved watermark is the default of every new montage: the front copies it into `scene.watermark`."""
  sent = body.model_fields_set
  changes: dict = {}
  if "watermark" in sent:
    changes["watermark"] = body.watermark.model_dump(exclude_unset=True) if body.watermark is not None else None
  if "theme" in sent and body.theme is not None:
    changes["theme"] = body.theme
  return await user_settings.update_settings(user, changes)
