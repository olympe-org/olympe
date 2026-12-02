"""Per user storage quota (eviction, never blocking) and daily render limit.

Quota: 2 GB by default, set globally (`storage_user_quota_gb`), by the account's offer, or per user (the
account's own adjustment wins over its offer). It NEVER blocks a
render: when a batch ends over quota, the files of the OLDEST videos are removed (metadata and
scene kept, regeneration offered) until back under it, PINNED VIDEOS INCLUDED (decision of 01/12: a
pin protects from the retention period, not from the quota). Never a video younger than 24 h, being
downloaded, or from the batch that just ended; if that is not enough the excess is tolerated. One
summary e-mail per eviction. `evict_for_user` is the rule to call wherever an account goes over its
space (a downgrade to the free offer, an offer's limit).

Limit: renders per day (Paris time), off by default (0 = unlimited), global with per user
overrides, to react to abuse. A batch is accepted or refused as a WHOLE."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .. import offers
from ..pg import fetch_one
from ..services import email
from ..services.clipper_errors import ClipperError
from . import retention
from .settings import GB, Policy, load_policy

DAY_TIMEZONE = ZoneInfo("Europe/Paris")
# The quota NEVER removes a file during its first day, whatever the admin setting says: several
# downloads sent together must all be there. A longer `storage_eviction_min_age_hours` applies.
QUOTA_PROTECTION_FLOOR_HOURS = 24.0
RENDER_LIMIT_REACHED = "RENDER_LIMIT_REACHED"


# ── Quota ────────────────────────────────────────────────────────────────────

def effective_quota_bytes(user: dict, policy: Policy) -> int:
  """0 = no quota. The account's own adjustment wins, then its offer, then the global value."""
  override = user.get("storage_quota_bytes")
  if override is not None:
    return int(override)
  plan = offers.plan(user.get("offer") or "")
  return plan["storage_bytes"] if plan else policy.user_quota_bytes


async def used_bytes(user_id: str) -> int:
  row = await fetch_one(
    """
    SELECT (
      (SELECT coalesce(sum(file_size_bytes), 0) FROM orphee_montage_renders
        WHERE user_id = %(u)s AND status = 'done' AND file_state = 'available')
      + (SELECT coalesce(sum(file_size_bytes), 0) FROM orphee_jobs
        WHERE user_id = %(u)s AND status = 'done' AND file_state = 'available')
    )::bigint AS total
    """,
    {"u": user_id},
  )
  return int(row["total"])


@dataclass
class EvictionResult:
  evicted: list[str]
  freed_bytes: int
  over_quota_bytes: int      # excess left, and tolerated, after eviction
  mail_sent: bool = False
  pinned: int = 0            # how many of the evicted videos were pinned


async def evict_for_user(user: dict, protected_render_ids: list[str], policy: Optional[Policy] = None) -> EvictionResult:
  policy = policy or await load_policy()
  quota = effective_quota_bytes(user, policy)
  user_id = str(user["id"])
  if quota <= 0:
    return EvictionResult([], 0, 0)
  over = await used_bytes(user_id) - quota
  if over <= 0:
    return EvictionResult([], 0, 0)

  protected = {str(i) for i in protected_render_ids}
  evicted: list[str] = []
  evicted_pinned = 0
  freed = 0
  # Oldest first, pinned or not; the search already excludes videos younger than `eviction_min_age_hours`
  # and those being read.
  protected_hours = max(policy.eviction_min_age_hours, QUOTA_PROTECTION_FLOOR_HOURS)
  candidates = [("render", r) for r in await retention.find_expired_renders(0, user_id=user_id, only_before_age_hours=protected_hours, include_pinned=True)]
  candidates += [("job", r) for r in await retention.find_expired_jobs(None, user_id=user_id, only_before_age_hours=protected_hours, include_pinned=True)]
  candidates.sort(key=lambda c: c[1]["finished_at"])        # renders and plain downloads, oldest first
  for kind, row in candidates:
    if freed >= over:
      break
    if str(row["id"]) in protected:
      continue
    purge = retention.purge_render_files if kind == "render" else retention.purge_job_files
    result = await purge([row], "quota", "evicted")
    if result.items:
      evicted.append(str(row["id"]))
      evicted_pinned += bool(row.get("pinned"))
      freed += int(row.get("file_size_bytes") or result.freed_bytes or 0)
  mail_sent = False
  if evicted:
    try:
      await email.send_render_eviction_notice(user_id, len(evicted), pinned=evicted_pinned)
      mail_sent = True
    except Exception as e:  # the e-mail never undoes the eviction
      print(f"[storage] mail d'éviction non envoyé à {user_id} : {e}")
  return EvictionResult(evicted, freed, max(over - freed, 0), mail_sent, evicted_pinned)


async def get_user(user_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_users WHERE id = %s", (user_id,))


async def evict_after_batch(user_id: str, batch_render_ids: list[str]) -> Optional[EvictionResult]:
  """Called when a batch of renders ends: one pass, one e-mail."""
  user = await get_user(user_id)
  if user is None:
    return None
  result = await evict_for_user(user, batch_render_ids)
  if result.evicted:
    print(f"[storage] quota : {len(result.evicted)} ancienne(s) vidéo(s) retirée(s) pour {user_id} "
          f"({result.freed_bytes / 1e6:.0f} Mo libérés, dépassement restant {result.over_quota_bytes / 1e6:.0f} Mo)")
  return result


# ── Daily limit ───────────────────────────────────────────────────────────

class RenderLimitReached(ClipperError):
  def __init__(self, limit: int, used: int, requested: int, resets_at: datetime):
    local_reset = resets_at.astimezone(DAY_TIMEZONE)
    when = local_reset.strftime("%H:%M")
    remaining = max(limit - used, 0)
    super().__init__(
      RENDER_LIMIT_REACHED,
      f"Limite de {limit} rendu(s) par jour atteinte ({used} déjà lancé(s) aujourd'hui, {requested} demandé(s)). "
      f"Le compteur se remet à zéro à {when} (heure de Paris).",
      action=(f"Il te reste {remaining} rendu(s) aujourd'hui : relance avec moins d'extraits, ou réessaie après {when}."
              if requested > 1 and remaining else f"Réessaie après {when}."),
    )
    self.limit, self.used, self.requested, self.resets_at = limit, used, requested, resets_at

  def to_dict(self) -> dict:
    return {**super().to_dict(), "limit": self.limit, "used": self.used, "requested": self.requested,
            "resets_at": self.resets_at.isoformat()}


def day_bounds(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
  """[midnight, next midnight[ in Paris time, as UTC."""
  local = (now or datetime.now(timezone.utc)).astimezone(DAY_TIMEZONE)
  start = local.replace(hour=0, minute=0, second=0, microsecond=0)
  end = (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
  return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def effective_daily_limit(user: dict, policy: Policy) -> int:
  """0 = unlimited. The account's own adjustment (even 0) wins, then its offer, then the global value."""
  override = user.get("render_daily_limit")
  if override is not None:
    return int(override)
  plan = offers.plan(user.get("offer") or "")
  return (plan["renders_per_day"] or 0) if plan else policy.render_daily_limit


async def renders_today(user_id: str, now: Optional[datetime] = None) -> int:
  start, _ = day_bounds(now)
  row = await fetch_one(
    "SELECT count(*)::int AS n FROM orphee_montage_renders WHERE user_id = %s AND created_at >= %s", (user_id, start),
  )
  return int(row["n"])


async def assert_within_daily_limit(user: dict, requested: int = 1, now: Optional[datetime] = None) -> None:
  """Raises RenderLimitReached if `requested` renders would exceed the daily limit: all or nothing for
  a batch. Admins are exempt."""
  if user.get("is_admin"):
    return
  policy = await load_policy()
  limit = effective_daily_limit(user, policy)
  if limit <= 0:
    return
  used = await renders_today(str(user["id"]), now)
  if used + requested > limit:
    raise RenderLimitReached(limit, used, requested, day_bounds(now)[1])


async def set_user_limits(user_id: str, quota_gb: Optional[float], daily_limit: Optional[int],
                          reset_quota: bool, reset_daily_limit: bool) -> Optional[dict]:
  """Per user overrides; `reset_*` restores the global value (NULL)."""
  sets, params = [], []
  if reset_quota or quota_gb is not None:
    sets.append("storage_quota_bytes = %s")
    params.append(None if reset_quota else int(quota_gb * GB))
  if reset_daily_limit or daily_limit is not None:
    sets.append("render_daily_limit = %s")
    params.append(None if reset_daily_limit else int(daily_limit))
  if not sets:
    return await get_user(user_id)
  return await fetch_one(
    f"UPDATE orphee_users SET {', '.join(sets)} WHERE id = %s RETURNING id, username, storage_quota_bytes, render_daily_limit",
    (*params, user_id),
  )
