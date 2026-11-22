"""Outils admin de stockage — réservés à l'admin (jamais de consommation
d'un utilisateur visible par un autre) : statistiques, purges manuelles avec
`dry_run`, limites par utilisateur. Jamais de suppression de données en base,
jamais un fichier en cours d'utilisation (mêmes règles que le nettoyeur : voir
storage/retention.py). Chaque purge RÉELLE est écrite dans le journal d'audit
des réglages admin (qui, quoi, combien d'espace libéré)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import admin_settings
from ..storage import quota, reservations, retention, stats
from ..storage.settings import GB, load_policy
from .admin import require_admin

router = APIRouter()

AUDIT_PREFIX = "storage_purge:"


class PurgeRequest(BaseModel):
  # Par défaut SIMULATION : rien n'est supprimé tant que `dry_run` n'est pas explicitement false.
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
  """Les dernières purges réelles (qui, quoi, combien libéré)."""
  entries = [e for e in await admin_settings.get_audit_log(None, 500) if e["setting_key"].startswith(AUDIT_PREFIX)]
  return [{"kind": e["setting_key"][len(AUDIT_PREFIX):], "by": str(e["changed_by"]), "at": e["changed_at"], **e["after_value"]}
          for e in entries[:max(1, min(limit, 200))]]


@router.post("/purge/proxies")
async def purge_proxies(body: SourcePurgeRequest, admin: dict = Depends(require_admin)):
  """Proxys 720p, audios et 360p de TOUTES les sources (ou d'une seule). Les
  miniatures restent ; une source avec une tâche en cours n'est pas touchée."""
  rows = await retention.find_expirable_sources(0, source_id=body.source_id)
  result = await retention.purge_source_files(rows, retention.REASON_ADMIN, body.dry_run)
  out = await _finish("proxies", {"source_id": body.source_id}, result, admin)
  if body.source_id and not rows:
    out["note"] = "Rien à purger : fichiers déjà supprimés, source inconnue, ou tâche en cours sur cette source."
  return out


@router.post("/purge/intermediates")
async def purge_intermediates(body: PurgeRequest, admin: dict = Depends(require_admin)):
  """Tous les fichiers intermédiaires et dossiers temporaires qui ne servent
  à aucune tâche en cours (y compris ceux gardés 48 h pour une reprise)."""
  candidates = await retention.find_tmp_candidates(0, 0, force_all_inactive=True)
  return await _finish("intermediates", {}, await retention.purge_tmp(candidates, body.dry_run), admin)


@router.post("/purge/expired-renders")
async def purge_expired_renders(body: PurgeRequest, admin: dict = Depends(require_admin)):
  """Les rendus plus vieux que la durée de rétention (30 jours par défaut),
  sans attendre le prochain passage du nettoyeur."""
  policy = await load_policy()
  rows = await retention.find_expired_renders(policy.render_ttl_days)
  result = await retention.purge_render_files(rows, retention.REASON_ADMIN, "expired", body.dry_run)
  result.merge(await retention.purge_job_files(                       # + téléchargements simples
    await retention.find_expired_jobs(policy.render_ttl_days), retention.REASON_ADMIN, "expired", body.dry_run))
  return await _finish("expired_renders", {"older_than_days": policy.render_ttl_days}, result, admin)


@router.post("/purge/user-renders")
async def purge_user_renders(body: UserPurgeRequest, admin: dict = Depends(require_admin)):
  """ALL of a user's render files (their videos stay in their history and can be regenerated), except renders
  being downloaded and pinned videos (unless `include_pinned`)."""
  if await quota.get_user(body.user_id) is None:
    raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  rows = await retention.find_expired_renders(0, user_id=body.user_id, include_pinned=body.include_pinned)
  result = await retention.purge_render_files(rows, retention.REASON_ADMIN, "deleted", body.dry_run)
  result.merge(await retention.purge_job_files(
    await retention.find_expired_jobs(0, user_id=body.user_id, include_pinned=body.include_pinned),
    retention.REASON_ADMIN, "deleted", body.dry_run))
  return await _finish("user_renders", {"user_id": body.user_id, "include_pinned": body.include_pinned}, result, admin)


@router.post("/purge/orphans")
async def purge_orphans(body: PurgeRequest, admin: dict = Depends(require_admin)):
  """Fichiers sans ligne en base (dossiers de sources/ et renders/), sans délai de grâce."""
  orphans = await retention.find_orphans(0, force=True)
  return await _finish("orphans", {}, await retention.purge_orphans(orphans, body.dry_run), admin)


@router.put("/users/{user_id}/limits")
async def set_user_limits(user_id: str, body: UserLimitsRequest, admin: dict = Depends(require_admin)):
  """Surcharge par utilisateur du quota d'espace et de la limite de rendus par
  jour (les `reset_*` remettent la valeur globale)."""
  row = await quota.set_user_limits(
    user_id, body.storage_quota_gb, body.render_daily_limit, body.reset_storage_quota, body.reset_render_daily_limit,
  )
  if row is None:
    raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  await admin_settings.write_audit(
    f"storage_user_limits:{user_id}", body.model_dump(exclude_none=True), str(admin["id"]),
  )
  return {
    "user_id": user_id, "username": row.get("username"),
    "storage_quota_bytes": row.get("storage_quota_bytes"), "storage_quota_gb": (row["storage_quota_bytes"] / GB) if row.get("storage_quota_bytes") is not None else None,
    "render_daily_limit": row.get("render_daily_limit"),
  }
