"""Share links v2 (migration 80): a duration of the owner's choice, ONE active link per video
(creating a new one revokes the old one), revocation, every kind of video.

The token is random and opaque and checked in the database, so unlike the old 48-hour signed link
it can be revoked. An invalid link (unknown, expired, revoked) and an unavailable video (file
expired, evicted or deleted) are two different cases for the visitor."""
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from .. import pg
from .constants import DEFAULT_SHARE_DURATION

# None = no end date of its own: the link lives as long as the file.
_DURATIONS = {"24h": timedelta(hours=24), "48h": timedelta(hours=48), "7d": timedelta(days=7), "until_file_expires": None}

_STILL_VALID = "revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())"


async def create_share(user_id: str, kind: str, video_id: str, duration: str = DEFAULT_SHARE_DURATION) -> dict:
  """A new active link; the video's previous link, if any, is revoked (`revoked_reason = replaced`)
  in the same transaction.

  A per-video lock queues two simultaneous creations, so the unique index never fires and stays
  a safety net."""
  delta = _DURATIONS[duration]
  async with pg.transaction() as conn:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"share:{video_id}",))
    await conn.execute(
      "UPDATE orphee_video_shares SET revoked_at = now(), revoked_reason = 'replaced' "
      "WHERE video_id = %s AND revoked_at IS NULL", (video_id,))
    cursor = await conn.execute(
      "INSERT INTO orphee_video_shares (token, video_kind, video_id, user_id, duration, expires_at) "
      "VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
      (secrets.token_urlsafe(32), kind, video_id, user_id, duration, datetime.now(timezone.utc) + delta if delta else None),
    )
    return dict(await cursor.fetchone())


async def get_active_share(video_id: str) -> Optional[dict]:
  """The video's active link (not revoked, not expired), else None."""
  return await pg.fetch_one(f"SELECT * FROM orphee_video_shares WHERE video_id = %s AND {_STILL_VALID}", (video_id,))


async def revoke_share(video_id: str) -> bool:
  """Revoke the active link; False if there was none (idempotent)."""
  row = await pg.fetch_one(
    "UPDATE orphee_video_shares SET revoked_at = now(), revoked_reason = 'revoked' "
    "WHERE video_id = %s AND revoked_at IS NULL RETURNING id", (video_id,))
  return row is not None


async def find_valid_share(token: str) -> Optional[dict]:
  """The link for `token` if it is active; None for an unknown, revoked or expired token (deliberately indistinguishable)."""
  return await pg.fetch_one(f"SELECT * FROM orphee_video_shares WHERE token = %s AND {_STILL_VALID}", (token,))
