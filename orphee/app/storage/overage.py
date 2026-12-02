"""An account over its storage quota: warning first, removal later (decision of 02/12, advice of the front).

Where it starts: the offer or the quota is lowered by an administrator (`check_user`). The account is marked
(`storage_over_since`) and warned by e-mail; the app shows the same date (`over_quota_since`,
`eviction_at` in the storage views). STORAGE_OVERAGE_GRACE_DAYS later the cleaner removes the OLDEST videos,
pinned included, until the account is back under its quota (`quota.evict_for_user`: never a video younger than
24 h, being read, or being made; a render in progress is not counted nor touched). Back under the quota
earlier (the user deleted or downloaded something, or the quota went up), the mark is cleared and nothing
is removed. 0 days = removed at once, without notice."""
from datetime import datetime, timedelta, timezone
from typing import Optional

from .. import config, pg
from ..services import email
from . import quota
from .settings import load_policy


def eviction_at(user: dict) -> Optional[datetime]:
  since = user.get("storage_over_since")
  return since + timedelta(days=config.STORAGE_OVERAGE_GRACE_DAYS) if since else None


async def _clear(user_id: str) -> None:
  await pg.fetch_one("UPDATE orphee_users SET storage_over_since = NULL WHERE id = %s RETURNING id", (user_id,))


async def check_user(user_id: str) -> Optional[dict]:
  """After a change of offer or quota: marks and warns the account if it is over, clears the mark if not.
  Returns {"over_bytes", "eviction_at", "evicted"} when over, else None."""
  user = await quota.get_user(user_id)
  if user is None:
    return None
  policy = await load_policy()
  limit = quota.effective_quota_bytes(user, policy)
  over = (await quota.used_bytes(user_id) - limit) if limit > 0 else 0
  if over <= 0:
    if user.get("storage_over_since"):
      await _clear(user_id)
    return None
  grace = config.STORAGE_OVERAGE_GRACE_DAYS
  if grace <= 0:
    result = await quota.evict_for_user(user, [], policy)
    await _clear(user_id)
    return {"over_bytes": over, "eviction_at": None, "evicted": len(result.evicted)}
  if not user.get("storage_over_since"):
    row = await pg.fetch_one(
      "UPDATE orphee_users SET storage_over_since = now() WHERE id = %s AND storage_over_since IS NULL RETURNING storage_over_since",
      (user_id,))
    if row:
      user["storage_over_since"] = row["storage_over_since"]
      try:
        await email.send_storage_overage_notice(user_id, over, limit, eviction_at(user))
      except Exception as e:  # the e-mail never blocks the change of offer
        print(f"[storage] mail de dépassement non envoyé à {user_id} : {e}")
  return {"over_bytes": over, "eviction_at": eviction_at(user), "evicted": 0}


async def enforce_due() -> int:
  """Run by the cleaner: for every marked account, clears the mark if it is back under its quota, or removes
  the oldest videos once the delay is over. Returns how many videos were removed."""
  policy = await load_policy()
  removed = 0
  rows = await pg.fetch_all("SELECT * FROM orphee_users WHERE storage_over_since IS NOT NULL")
  for user in rows:
    user_id = str(user["id"])
    limit = quota.effective_quota_bytes(user, policy)
    if limit <= 0 or await quota.used_bytes(user_id) <= limit:
      await _clear(user_id)
      continue
    if datetime.now(timezone.utc) < eviction_at(user):
      continue
    result = await quota.evict_for_user(user, [], policy)
    removed += len(result.evicted)
    if await quota.used_bytes(user_id) <= limit:
      await _clear(user_id)
  return removed
