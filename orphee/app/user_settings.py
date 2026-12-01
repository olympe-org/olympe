"""User settings: the default watermark (reused by every new montage) and the theme (docs/projects.md).

No row exists before the first save; defaults are returned until then (the watermark is the
account's @). Every change archives the former state (orphee_user_settings_history)."""
import logging
from typing import Annotated, Optional

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import pg
from .montage.constants import COLOR_PATTERN, DEFAULT_TEXT_COLOR, MAX_WATERMARK_LENGTH, WATERMARK_DEFAULT_OPACITY_PCT

DEFAULT_THEME = "dark"
DEFAULT_NOTIFICATIONS = {"task": True, "browser": True, "expiry": True, "news": False}
# null: no preference chosen yet, the front decides what to show.
DEFAULT_PREFERENCES = {"subtitle_language": None, "accent_color": None}


class NotificationsPatch(BaseModel):
  model_config = ConfigDict(extra="forbid")

  task: Optional[bool] = None
  browser: Optional[bool] = None
  expiry: Optional[bool] = None
  news: Optional[bool] = None


def merge_preferences(stored: Optional[dict], changes: dict) -> dict:
  """The stored object with `changes` applied (notifications key by key)."""
  result = dict(stored or {})
  for key in DEFAULT_PREFERENCES:
    if key in changes:
      result[key] = changes[key]
  if changes.get("notifications"):
    result["notifications"] = {**result.get("notifications", {}),
                               **{k: v for k, v in changes["notifications"].items() if v is not None}}
  return result


async def wants_notification(user_id: str, key: str) -> bool:
  """Whether this account accepts that mail. Unreadable settings keep the default."""
  try:
    row = await pg.fetch_one("SELECT preferences FROM orphee_user_settings WHERE user_id = %s", (user_id,))
  except Exception as e:  # noqa: BLE001 - a mail is never lost because of the settings table
    logging.getLogger(__name__).warning("Notification preferences unreadable: %s", e)
    return DEFAULT_NOTIFICATIONS[key]
  return ((row or {}).get("preferences") or {}).get("notifications", {}).get(key, DEFAULT_NOTIFICATIONS[key])


class WatermarkPatch(BaseModel):
  """Only the fields sent are changed; the others keep their current value."""
  model_config = ConfigDict(extra="forbid")

  text: Optional[Annotated[str, Field(max_length=MAX_WATERMARK_LENGTH)]] = None
  color: Optional[Annotated[str, Field(pattern=COLOR_PATTERN)]] = None
  opacity_pct: Optional[Annotated[float, Field(ge=0.0, le=100.0)]] = None

  @field_validator("text")
  @classmethod
  def _not_blank(cls, value: Optional[str]) -> Optional[str]:
    if value is not None and not value.strip():
      raise ValueError("Le texte du filigrane ne peut pas être vide (envoie `watermark: null` pour revenir au @ du compte).")
    return value.strip() if value is not None else None


def default_watermark(username: str) -> dict:
  """The initial watermark: the account's @, white, default opacity."""
  handle = username if username.startswith("@") else f"@{username}"
  return {"text": handle[:MAX_WATERMARK_LENGTH], "color": DEFAULT_TEXT_COLOR, "opacity_pct": WATERMARK_DEFAULT_OPACITY_PCT}


def settings_view(user: dict, row: Optional[dict]) -> dict:
  row = row or {}
  stored = row.get("watermark")
  watermark = {**default_watermark(user["username"]), **(stored or {})}
  return {
    "watermark": {**watermark, "customized": stored is not None},
    "theme": row.get("theme") or DEFAULT_THEME,
    **{key: (row.get("preferences") or {}).get(key, default) for key, default in DEFAULT_PREFERENCES.items()},
    "notifications": {**DEFAULT_NOTIFICATIONS, **((row.get("preferences") or {}).get("notifications") or {})},
    "updated_at": row.get("updated_at"),
  }


def _json(value: Optional[dict]) -> Optional[Jsonb]:
  return Jsonb(value) if value is not None else None


# ── Reading ──────────────────────────────────────────────────────────────────

async def get_settings(user: dict) -> dict:
  row = await pg.fetch_one("SELECT * FROM orphee_user_settings WHERE user_id = %s", (str(user["id"]),))
  return settings_view(user, row)


async def get_settings_or_defaults(user: dict) -> dict:
  """For `GET /montage/config`: a database problem (the table not migrated yet) must never break the
  montage configuration, so the defaults are returned instead."""
  try:
    return await get_settings(user)
  except Exception as e:  # noqa: BLE001 - the config is served whatever happens
    logging.getLogger(__name__).warning("User settings unreadable, using defaults: %s", e)
    return settings_view(user, None)


# ── Saving ───────────────────────────────────────────────────────────────────

async def update_settings(user: dict, changes: dict) -> dict:
  """Save the fields in `changes`: `watermark` (a partial dict, or None to go back to the default)
  and/or `theme`. The previous state is archived."""
  user_id = str(user["id"])
  async with pg.transaction() as conn:
    cursor = await conn.execute("SELECT * FROM orphee_user_settings WHERE user_id = %s FOR UPDATE", (user_id,))
    current = await cursor.fetchone()

    watermark = (current or {}).get("watermark")
    theme = (current or {}).get("theme")
    if "watermark" in changes:
      patch = changes["watermark"]
      watermark = None if patch is None else {**default_watermark(user["username"]), **(watermark or {}), **patch}
    if "theme" in changes:
      theme = changes["theme"]
    stored = (current or {}).get("preferences")
    preferences = merge_preferences(stored, changes) or None

    if current is None and watermark is None and theme is None and preferences is None:
      return settings_view(user, None)  # nothing to store: no empty row
    if (current is not None and watermark == current["watermark"] and theme == current["theme"]
        and preferences == stored):
      return settings_view(user, dict(current))  # identical save: nothing is written

    if current is not None:
      await conn.execute(
        "INSERT INTO orphee_user_settings_history (user_id, watermark, theme, preferences) VALUES (%s, %s, %s, %s)",
        (user_id, _json(current["watermark"]), current["theme"], _json(stored)))
    cursor = await conn.execute(
      "INSERT INTO orphee_user_settings (user_id, watermark, theme, preferences) VALUES (%s, %s, %s, %s) "
      "ON CONFLICT (user_id) DO UPDATE SET watermark = EXCLUDED.watermark, theme = EXCLUDED.theme, "
      "preferences = EXCLUDED.preferences RETURNING *",
      (user_id, _json(watermark), theme, _json(preferences)))
    return settings_view(user, dict(await cursor.fetchone()))
