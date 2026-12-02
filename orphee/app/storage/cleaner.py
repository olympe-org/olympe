"""Periodic cleaner, run by the worker: applies the retention policy, warns users before their videos
expire and frees space early when the disk fills up.

A single cleaner is active at a time (PostgreSQL advisory lock). It never deletes a file used by a
running task, and every deletion is logged (path, size, reason) by fsops.delete_path."""
import asyncio
import traceback
from ..account import deletion
from ..account import store as account_store
from ..account import export as data_export
from dataclasses import dataclass
from typing import Optional

import psycopg

from ..config import DATABASE_URL, STORAGE_CLEANER_INTERVAL_SECONDS
from .. import trace_retention
from ..services import email
from . import fsops, overage, reservations, retention
from .settings import Policy, load_policy

# arbitrary but fixed: the same lock for every worker
CLEANER_LOCK_KEY = 7_346_201
# percentage points below the threshold that an emergency purge aims for
PRESSURE_HYSTERESIS_POINTS = 2.0
_KEEPALIVE_KWARGS = {"keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3}


@dataclass
class CleanupReport:
  result: retention.PurgeResult
  notified_renders: int = 0
  pressure: Optional[dict] = None

  def summary(self) -> str:
    return (f"{len(self.result.items)} élément(s) supprimé(s), {self.result.freed_bytes / 1e6:.0f} Mo libérés, "
            f"{self.notified_renders} vidéo(s) annoncée(s), {len(self.result.failures)} échec(s)")


async def notify_expiring_renders(policy: Policy) -> int:
  """One e-mail per user and pass listing their RENDERS about to expire; each is announced once (marked
  before sending). Never downloads: kept 48 h, the notice would leave as soon as they finish."""
  if policy.render_expiry_notice_days <= 0:
    return 0
  by_user: dict[str, list[dict]] = {}
  for row in await retention.find_renders_to_notify(policy.render_ttl_days, policy.render_expiry_notice_days):
    if await retention.claim_expiry_notice(str(row["id"])):
      by_user.setdefault(str(row["user_id"]), []).append(row)
  for user_id, renders in by_user.items():
    try:
      await email.send_render_expiry_notice(user_id, renders)
    except Exception as e:  # a failed e-mail never blocks the cleaning
      print(f"[storage] mail d'expiration non envoyé à {user_id} : {e}")
  return sum(len(v) for v in by_user.values())


async def relieve_disk_pressure(policy: Policy, usage: Optional[fsops.DiskUsage] = None) -> Optional[dict]:
  """At the purge threshold (75 % by default), frees space EARLY without waiting for retention periods:
  first the proxies and audio unused for longest, then the oldest videos. Never a file in use nor a
  video younger than `eviction_min_age_hours`. Stops 2 points below the threshold, so that the next
  pass does not start again at once."""
  usage = usage or fsops.disk_usage()
  if usage.used_percent < policy.purge_threshold_percent:
    return None
  target_used = usage.total * (policy.purge_threshold_percent - PRESSURE_HYSTERESIS_POINTS) / 100
  to_free = max(int(usage.used - target_used), 0)
  freed = retention.PurgeResult(dry_run=False)

  for row in await retention.find_expirable_sources(0):
    if freed.freed_bytes >= to_free:
      break
    freed.merge(await retention.purge_source_files([row], retention.REASON_EMERGENCY))
  if freed.freed_bytes < to_free:
    candidates = [("render", r) for r in await retention.find_expired_renders(0, only_before_age_hours=policy.eviction_min_age_hours)]
    candidates += [("job", r) for r in await retention.find_expired_jobs(None, only_before_age_hours=policy.eviction_min_age_hours)]
    candidates.sort(key=lambda c: c[1]["finished_at"])                    # oldest first, renders and downloads together
    for kind, row in candidates:
      if freed.freed_bytes >= to_free:
        break
      purge = retention.purge_render_files if kind == "render" else retention.purge_job_files
      freed.merge(await purge([row], retention.REASON_EMERGENCY, "expired"))
  return {"used_percent": round(usage.used_percent, 1), "needed_bytes": to_free, "freed_bytes": freed.freed_bytes,
          "result": freed}


async def run_cleanup() -> CleanupReport:
  """One full pass, without the lock (see run_cleanup_locked)."""
  policy = await load_policy()
  result = retention.PurgeResult(dry_run=False)

  rows = await retention.find_expirable_sources(policy.source_files_ttl_hours)
  result.merge(await retention.purge_source_files(rows, retention.REASON_EXPIRED))

  rows = await retention.find_purged_with_files()
  result.merge(await retention.purge_source_files(rows, retention.REASON_EXPIRED))

  rows = await retention.find_expired_renders(policy.render_ttl_days)
  result.merge(await retention.purge_render_files(rows, retention.REASON_EXPIRED, "expired"))

  rows = await retention.find_expired_jobs(policy.downloads)                 # downloads have their own duration
  result.merge(await retention.purge_job_files(rows, retention.REASON_EXPIRED, "expired"))

  candidates = await retention.find_tmp_candidates(policy.failed_intermediate_ttl_hours, policy.orphan_grace_hours)
  result.merge(await retention.purge_tmp(candidates))

  orphans = await retention.find_orphans(policy.orphan_grace_hours)
  result.merge(await retention.purge_orphans(orphans))

  try:
    await data_export.cleanup()                   # expiry and leftovers of the data archives
  except Exception as e:  # noqa: BLE001 - never blocks the rest of the cleaning
    print(f"[storage] nettoyage des archives de données impossible : {e}")

  try:
    await account_store.purge_old_rate_events()   # callers who never came back
  except Exception as e:  # noqa: BLE001
    print(f"[storage] anciens compteurs non purgés : {e}")

  try:
    removed = await trace_retention.purge_traces()  # journals older than TRACE_RETENTION_DAYS (6 months)
    if any(removed.values()):
      print("[traces] purge : " + ", ".join(f"{n} {k}" for k, n in removed.items() if n))
  except Exception as e:  # noqa: BLE001
    print(f"[storage] traces anciennes non purgées : {e}")

  try:
    removed_over = await overage.enforce_due()   # accounts over their quota whose delay is over
    if removed_over:
      print(f"[storage] dépassement de quota : {removed_over} ancienne(s) vidéo(s) retirée(s)")
  except Exception as e:  # noqa: BLE001
    print(f"[storage] dépassements de quota non traités : {e}")

  try:
    await deletion.remove_leftover_folders()      # download folders of erased accounts still on disk
  except Exception as e:  # noqa: BLE001
    print(f"[storage] restes de comptes supprimés non traités : {e}")

  notified = await notify_expiring_renders(policy)
  pressure = await relieve_disk_pressure(policy)
  if pressure is not None:
    result.merge(pressure.pop("result"))
    print(f"[storage] disque à {pressure['used_percent']} % : purge anticipée, "
          f"{pressure['freed_bytes'] / 1e6:.0f} Mo libérés sur {pressure['needed_bytes'] / 1e6:.0f} Mo visés")
  state = await reservations.current_state(policy)
  if state.blocked:  # new tasks wait: the admin is told (one alert per window)
    await reservations._alert_blocked(state)
  return CleanupReport(result, notified, pressure)


async def run_cleanup_locked() -> Optional[CleanupReport]:
  """One pass if this worker gets the lock, else None. It is a session lock on a dedicated connection
  with keepalives: if the worker dies, PostgreSQL releases it."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True, **_KEEPALIVE_KWARGS) as conn:
    cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (CLEANER_LOCK_KEY,))
    if not (await cursor.fetchone())[0]:
      return None
    try:
      return await run_cleanup()
    finally:
      await conn.execute("SELECT pg_advisory_unlock(%s)", (CLEANER_LOCK_KEY,))


async def cleaner_loop(shutdown: asyncio.Event, interval_seconds: float = STORAGE_CLEANER_INTERVAL_SECONDS) -> None:
  while not shutdown.is_set():
    try:
      report = await run_cleanup_locked()
      if report is not None and (report.result.items or report.notified_renders or report.result.failures):
        print(f"[storage] nettoyage : {report.summary()}")
    except Exception as e:
      print(f"[storage] nettoyeur erreur : {e!r}\n{traceback.format_exc()}")
    try:
      await asyncio.wait_for(shutdown.wait(), timeout=interval_seconds)
    except asyncio.TimeoutError:
      pass
