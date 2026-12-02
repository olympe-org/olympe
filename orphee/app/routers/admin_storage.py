"""Admin storage tools: statistics, manual purges with `dry_run`, and per user limits. No database
row is deleted and no file in use is touched (same rules as the cleaner, storage/retention). Every
REAL purge is written to the settings audit log."""
import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import admin_settings
from ..api_models import ApiModel
from ..http_errors import api_error
from ..storage import overage, quota, reservations, retention, stats
from ..storage.settings import GB, load_policy
from .admin import require_admin

router = APIRouter()

AUDIT_PREFIX = "storage_purge:"


class PurgeRequest(BaseModel):
  # SIMULATION by default: nothing is deleted unless `dry_run` is explicitly false.
  dry_run: bool = True


class SourcePurgeRequest(PurgeRequest):
  source_id: Optional[str] = Field(None, description="Une seule source ; absent = toutes")


class UserPurgeRequest(PurgeRequest):
  user_id: str
  # Pinned videos are never purged unless explicitly asked for here.
  include_pinned: bool = False


class UserLimitsRequest(BaseModel):
  storage_quota_gb: Optional[float] = Field(None, ge=0, description="0 = pas de quota")
  render_daily_limit: Optional[int] = Field(None, ge=0, description="0 = illimité")
  reset_storage_quota: bool = False
  reset_render_daily_limit: bool = False


async def _finish(kind: str, scope: dict, result: retention.PurgeResult, admin: dict) -> dict:
  body = {**result.as_dict(), "kind": kind, "scope": scope}
  if not result.dry_run:
    await admin_settings.write_audit(
      f"{AUDIT_PREFIX}{kind}",
      {"scope": scope, "freed_bytes": result.freed_bytes, "count": len(result.items), "failures": result.failures},
      str(admin["id"]),
    )
  return body


@router.get("/stats")
async def storage_stats(_: dict = Depends(require_admin)):
  return await stats.collect(await load_policy())


@router.get("/reservations")
async def storage_reservations(_: dict = Depends(require_admin)):
  state = await reservations.current_state()
  rows = await stats.reservation_rows()
  return {
    "total_bytes": state.reserved, "available_for_new_tasks_bytes": state.available, "new_tasks_blocked": state.blocked,
    "reservations": [{"id": str(r["id"]), "task_id": str(r["task_id"]) if r["task_id"] else None, "kind": r["kind"],
                      "bytes": int(r["bytes"]), "created_at": r["created_at"]} for r in rows],
  }


@router.get("/purges")
async def purge_journal(limit: int = 50, _: dict = Depends(require_admin)):
  """Latest real purges: who, what and how much was freed."""
  entries = [e for e in await admin_settings.get_audit_log(None, 500) if e["setting_key"].startswith(AUDIT_PREFIX)]
  return [{"kind": e["setting_key"][len(AUDIT_PREFIX):], "by": str(e["changed_by"]), "at": e["changed_at"], **e["after_value"]}
          for e in entries[:max(1, min(limit, 200))]]


@router.post("/purge/proxies")
async def purge_proxies(body: SourcePurgeRequest, admin: dict = Depends(require_admin)):
  """720p proxies, audio and 360p files of ALL sources, or of one. Thumbnails stay; a source with a
  running task is left alone."""
  rows = await retention.find_expirable_sources(0, source_id=body.source_id)
  result = await retention.purge_source_files(rows, retention.REASON_ADMIN, body.dry_run)
  out = await _finish("proxies", {"source_id": body.source_id}, result, admin)
  if body.source_id and not rows:
    out["note"] = "Rien à purger : fichiers déjà supprimés, source inconnue, ou tâche en cours sur cette source."
  return out


@router.post("/purge/intermediates")
async def purge_intermediates(body: PurgeRequest, admin: dict = Depends(require_admin)):
  """All intermediate files and temporary folders no running task uses, including those kept for a resume."""
  candidates = await retention.find_tmp_candidates(0, 0, force_all_inactive=True)
  return await _finish("intermediates", {}, await retention.purge_tmp(candidates, body.dry_run), admin)


@router.post("/purge/expired-renders")
async def purge_expired_renders(body: PurgeRequest, admin: dict = Depends(require_admin)):
  """Files past their retention (renders 30 days, downloads 48 h by default), without waiting for the
  cleaner. `scope` gives both: `older_than_days` (renders) and `download_older_than_days`."""
  policy = await load_policy()
  rows = await retention.find_expired_renders(policy.render_ttl_days)
  result = await retention.purge_render_files(rows, retention.REASON_ADMIN, "expired", body.dry_run)
  result.merge(await retention.purge_job_files(                       # + plain downloads
    await retention.find_expired_jobs(policy.downloads), retention.REASON_ADMIN, "expired", body.dry_run))
  scope = {"older_than_days": policy.render_ttl_days, "download_older_than_days": policy.downloads.ttl_days}
  return await _finish("expired_renders", scope, result, admin)


@router.post("/purge/user-renders")
async def purge_user_renders(body: UserPurgeRequest, admin: dict = Depends(require_admin)):
  """ALL of a user's render files (their videos stay in their history and can be regenerated), except renders
  being downloaded and pinned videos (unless `include_pinned`)."""
  if await quota.get_user(body.user_id) is None:
    raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  rows = await retention.find_expired_renders(0, user_id=body.user_id, include_pinned=body.include_pinned)
  result = await retention.purge_render_files(rows, retention.REASON_ADMIN, "deleted", body.dry_run)
  result.merge(await retention.purge_job_files(
    await retention.find_expired_jobs(None, user_id=body.user_id, include_pinned=body.include_pinned),
    retention.REASON_ADMIN, "deleted", body.dry_run))
  return await _finish("user_renders", {"user_id": body.user_id, "include_pinned": body.include_pinned}, result, admin)


@router.post("/purge/orphans")
async def purge_orphans(body: PurgeRequest, admin: dict = Depends(require_admin)):
  """Files without a database row (sources/ and renders/), without a grace period."""
  orphans = await retention.find_orphans(0, force=True)
  return await _finish("orphans", {}, await retention.purge_orphans(orphans, body.dry_run), admin)


async def _account(user_id: str) -> dict:
  """The account, or `404 USER_NOT_FOUND` (a malformed identifier included)."""
  try:
    uuid.UUID(user_id)
    user = await quota.get_user(user_id)
  except ValueError:
    user = None
  if user is None:
    raise api_error(404, "USER_NOT_FOUND", "Utilisateur introuvable.")
  return user


class StorageQuotaOut(ApiModel):
  applied_bytes: int                    # 0 = no quota
  applied_gb: float
  source: Literal["account", "default"]
  default_bytes: int
  default_gb: float


class RenderDailyLimitOut(ApiModel):
  applied: int                          # 0 = unlimited
  source: Literal["account", "default"]
  configured: int                       # the account's value, or the default: what applies to a non-administrator
  default: int
  admin_exempt: bool                    # an administrator is never limited: `applied` is then 0


class UserLimitsOut(ApiModel):
  user_id: str
  username: str
  storage_quota: StorageQuotaOut
  render_daily_limit: RenderDailyLimitOut


@router.get("/users/{user_id}/limits", response_model=UserLimitsOut)
async def get_user_limits(user_id: str, _: dict = Depends(require_admin)):
  """The storage quota and the daily render limit of one account, as APPLIED (the same functions as
  the eviction and the launch check), where each comes from, and the default. `404 USER_NOT_FOUND`."""
  user = await _account(user_id)
  policy = await load_policy()
  applied_bytes = quota.effective_quota_bytes(user, policy)
  configured = quota.effective_daily_limit(user, policy)
  exempt = bool(user["is_admin"])
  return {
    "user_id": str(user["id"]), "username": user["username"],
    "storage_quota": {
      "applied_bytes": applied_bytes, "applied_gb": applied_bytes / GB,
      "source": "account" if user.get("storage_quota_bytes") is not None else "default",
      "default_bytes": policy.user_quota_bytes, "default_gb": policy.user_quota_bytes / GB,
    },
    "render_daily_limit": {
      "applied": 0 if exempt else configured,
      "source": "account" if user.get("render_daily_limit") is not None else "default",
      "configured": configured, "default": policy.render_daily_limit, "admin_exempt": exempt,
    },
  }


@router.put("/users/{user_id}/limits")
async def set_user_limits(user_id: str, body: UserLimitsRequest, admin: dict = Depends(require_admin)):
  """Per user override of the storage quota and daily render limit (`reset_*` restores the global
  value). `404 USER_NOT_FOUND`."""
  await _account(user_id)
  row = await quota.set_user_limits(
    user_id, body.storage_quota_gb, body.render_daily_limit, body.reset_storage_quota, body.reset_render_daily_limit,
  )
  if row is None:
    raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  over = await overage.check_user(user_id)          # a reduced quota: warning, then removal (docs/offres.md)
  await admin_settings.write_audit(
    f"storage_user_limits:{user_id}", body.model_dump(exclude_none=True), str(admin["id"]),
  )
  return {
    "user_id": user_id, "username": row.get("username"),
    "storage_quota_bytes": row.get("storage_quota_bytes"), "storage_quota_gb": (row["storage_quota_bytes"] / GB) if row.get("storage_quota_bytes") is not None else None,
    "render_daily_limit": row.get("render_daily_limit"),
    "over_quota": over,
  }
