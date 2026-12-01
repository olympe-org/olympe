
import uuid

import psutil
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.errors import NotNullViolation, UniqueViolation
from pydantic import BaseModel

from .. import admin_settings, clipper_store
from ..account import deletion
from ..auth import hash_password, require_auth
from ..http_errors import api_error
from ..db import get_db
from ..job_store import db_get_active_jobs_for_user

router = APIRouter()


# ── Admin dependency ──────────────────────────────────────────────────────────

async def require_admin(user: dict = Depends(require_auth)) -> dict:
  if not user["is_admin"]:
    raise api_error(403, "ADMIN_ONLY", "Accès réservé aux administrateurs.")
  return user


def _username_taken(username: str) -> HTTPException:
  return api_error(409, "USERNAME_TAKEN", f"Le nom d'utilisateur '{username}' est déjà pris.")


# ── Schemas ───────────────────────────────────────────────────────────────────

class CreateUserRequest(BaseModel):
  username: str
  password: str
  email: str | None = None
  is_admin: bool = False
  features: list[str] = []
  # DEPRECATED, no effect: kept so that existing callers are not broken. No file is ever removed
  # because of a number of downloads (retention, storage quota and disk protections remain).
  max_jobs: int = 1
  # None: not given, so the admin setting "clipper_default_monthly_quota" applies. 0 is a valid
  # explicit choice (no clipper credit).
  clipper_monthly_quota: int | None = None


class UpdateUserRequest(BaseModel):
  username:  str | None = None
  password:  str | None = None
  email:     str | None = None
  is_admin:  bool | None = None
  features:  list[str] | None = None
  max_jobs:  int | None = None      # deprecated, no effect (stored only)
  clipper_monthly_quota: int | None = None


class UpdateMetricsRequest(BaseModel):
  money_earned: float


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/users")
async def list_users(
  _: dict = Depends(require_admin),
  conn: psycopg.AsyncConnection = Depends(get_db),
):
  """All users with their latest job."""
  async with conn.cursor() as cur:
    await cur.execute("""
      SELECT
        u.id, u.username, u.email, u.is_admin, u.features, u.max_jobs,
        u.total_videos_created, u.total_duration_seconds, u.total_clips_used,
        u.clipper_monthly_quota,
        u.created_at,
        COALESCE(cu.analyses_succeeded, 0) AS clipper_analyses_this_month,
        COALESCE(cu.minutes_analyzed, 0)   AS clipper_minutes_this_month,
        COALESCE(cu.gemini_input_tokens + cu.gemini_output_tokens + cu.gemini_thinking_tokens, 0)
                                           AS clipper_gemini_tokens_this_month,
        COALESCE(cu.cost_estimate, 0)      AS clipper_cost_this_month,
        COALESCE(
          json_agg(
            json_build_object(
              'id',               j.id,
              'title',            j.title,
              'status',           j.status,
              'file_size_bytes',  j.file_size_bytes,
              'duration_seconds', j.duration_seconds,
              'created_at',       j.created_at
            ) ORDER BY j.created_at DESC
          ) FILTER (WHERE j.id IS NOT NULL),
          '[]'::json
        ) AS jobs
      FROM orphee_users u
      LEFT JOIN orphee_jobs j ON j.user_id = u.id AND j.status = 'done'
      LEFT JOIN orphee_clipper_usage cu ON cu.user_id = u.id AND cu.period_start = %s
      GROUP BY u.id, cu.user_id, cu.period_start      -- the primary keys: one usage row per account at most
      ORDER BY u.created_at
    """, (clipper_store.current_period()[0],))
    rows = await cur.fetchall()

  return [_format_user_row(r, await db_get_active_jobs_for_user(str(r["id"]))) for r in rows]


@router.post("/users", status_code=201)
async def create_user(
  body: CreateUserRequest,
  _: dict = Depends(require_admin),
  conn: psycopg.AsyncConnection = Depends(get_db),
):
  quota = body.clipper_monthly_quota
  if quota is None:
    quota = await admin_settings.get_effective("clipper_default_monthly_quota", 0)
  try:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        INSERT INTO orphee_users (username, password_hash, email, is_admin, features, max_jobs, clipper_monthly_quota)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id, username, email, is_admin, features, max_jobs, clipper_monthly_quota, created_at
        """,
        (body.username, hash_password(body.password), body.email, body.is_admin, body.features, body.max_jobs,
         quota),
      )
      row = await cur.fetchone()
    await conn.commit()
  except UniqueViolation:
    raise _username_taken(body.username)
  return {"id": str(row["id"]), "username": row["username"], "email": row["email"],
          "is_admin": row["is_admin"], "features": row["features"], "max_jobs": row["max_jobs"],
          "clipper_monthly_quota": row["clipper_monthly_quota"], "created_at": row["created_at"]}


@router.patch("/users/{user_id}")
async def update_user(
  user_id: str,
  body: UpdateUserRequest,
  _: dict = Depends(require_admin),
  conn: psycopg.AsyncConnection = Depends(get_db),
):
  fields, values = [], []

  if body.username  is not None: fields.append("username = %s");      values.append(body.username)
  if body.password  is not None: fields.append("password_hash = %s"); values.append(hash_password(body.password))
  if body.email     is not None: fields.append("email = %s");         values.append(body.email)
  if body.is_admin  is not None: fields.append("is_admin = %s");      values.append(body.is_admin)
  if body.features  is not None: fields.append("features = %s");      values.append(body.features)
  if body.max_jobs  is not None: fields.append("max_jobs = %s");      values.append(body.max_jobs)
  if body.clipper_monthly_quota is not None:
    fields.append("clipper_monthly_quota = %s"); values.append(body.clipper_monthly_quota)

  if not fields:
    raise api_error(400, "NOTHING_TO_UPDATE", "Aucun champ à mettre à jour.")

  values.append(user_id)
  async with conn.cursor() as cur:
    try:
      await cur.execute(
        f"UPDATE orphee_users SET {', '.join(fields)} WHERE id = %s RETURNING id",
        values,
      )
    except UniqueViolation:
      raise _username_taken(body.username)
    if not await cur.fetchone():
      raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  await conn.commit()

  return {"detail": "Utilisateur mis à jour."}


@router.post("/users/{user_id}/revoke")
async def revoke_user(
  user_id: str,
  _: dict = Depends(require_admin),
  conn: psycopg.AsyncConnection = Depends(get_db),
):
  """Revokes all of a user's tokens by incrementing token_version."""
  async with conn.cursor() as cur:
    await cur.execute(
      "UPDATE orphee_users SET token_version = token_version + 1 WHERE id = %s RETURNING id",
      (user_id,),
    )
    if not await cur.fetchone():
      raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  await conn.commit()
  return {"detail": "Tokens révoqués."}


@router.delete("/users/{user_id}")
async def delete_user(user_id: str, admin: dict = Depends(require_admin)):
  """Erases an account, by the same path as the owner's own deletion (account/deletion.py): the
  general statistics are kept anonymously, the action is written to the journal.

  `409 ACCOUNT_BUSY` while tasks are queued or running on the account."""
  try:
    uuid.UUID(user_id)
    await deletion.delete_account(user_id, deletion.BY_ADMIN, str(admin["id"]))
  except (ValueError, deletion.AccountNotFound):
    raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
  except deletion.AccountBusy:
    raise api_error(409, "ACCOUNT_BUSY", "Des tâches sont en cours ou en attente sur ce compte.",
                    action="Attends leur fin ou annule-les, puis recommence.")
  except NotNullViolation:
    # An administrator who granted credits is still named by those adjustments.
    raise api_error(409, "ACCOUNT_DELETION_REFUSED",
                    "Ce compte a attribué des crédits à d'autres comptes : il ne peut pas être supprimé.")
  return {"detail": "Utilisateur supprimé."}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _format_user_row(r: dict, active_jobs: list[dict]) -> dict:
  jobs = r.get("jobs") or []
  user_id = str(r["id"])
  return {
    "id":                     user_id,
    "username":               r["username"],
    "email":                  r.get("email"),
    "is_admin":               r["is_admin"],
    "features":               r["features"],
    "max_jobs":               r["max_jobs"],
    "total_videos_created":   r["total_videos_created"],
    "total_duration_seconds": r["total_duration_seconds"],
    "total_clips_used":       r["total_clips_used"],
    "created_at":             r["created_at"],
    "clipper": {
      "monthly_quota":        r["clipper_monthly_quota"],
      "analyses_this_month":  r["clipper_analyses_this_month"],
      "minutes_this_month":   float(r["clipper_minutes_this_month"]),
      "gemini_tokens_this_month": r["clipper_gemini_tokens_this_month"],
      "cost_this_month":      float(r["clipper_cost_this_month"]),
    },
    "active_jobs": [
      {"job_id": j["job_id"], "title": j["title"], "status": j["status"],
       "message": j.get("message"), "created_at": j["created_at"]}
      for j in active_jobs
    ],
    "jobs": [
      {"id": str(j["id"]), "title": j["title"], "status": j["status"],
       "file_size_bytes": j.get("file_size_bytes"), "duration_seconds": j.get("duration_seconds"),
       "created_at": j["created_at"]}
      for j in jobs
    ],
  }


@router.get("/metrics")
async def admin_metrics(
  _: dict = Depends(require_admin),
  conn: psycopg.AsyncConnection = Depends(get_db),
):
  """The totals of GET /metrics, and the revenue (`money_earned`, null until it is entered):
  administrators only."""
  async with conn.cursor() as cur:
    await cur.execute(
      "SELECT total_videos_created, total_duration_seconds, total_clips_used, money_earned FROM orphee_metrics LIMIT 1")
    row = await cur.fetchone()
  if not row:
    return {"total_videos_created": 0, "total_duration_seconds": 0, "total_clips_used": 0, "money_earned": None}
  return dict(row)


@router.patch("/metrics")
async def update_metrics(
  body: UpdateMetricsRequest,
  _: dict = Depends(require_admin),
  conn: psycopg.AsyncConnection = Depends(get_db),
):
  await conn.execute("UPDATE orphee_metrics SET money_earned = %s", (body.money_earned,))
  await conn.commit()
  return {"detail": "Métriques mises à jour."}


@router.get("/metrics/system")
async def system_metrics(_: dict = Depends(require_admin)):
  cpu = psutil.cpu_percent(interval=0.5)
  mem = psutil.virtual_memory()
  disk = psutil.disk_usage("/")
  net = psutil.net_io_counters()
  return {
    "cpu_percent": cpu,
    "ram": {
      "total_gb": round(mem.total / 1_073_741_824, 2),
      "used_gb":  round(mem.used  / 1_073_741_824, 2),
      "free_gb":  round(mem.available / 1_073_741_824, 2),
      "percent":  mem.percent,
    },
    "disk": {
      "total_gb": round(disk.total / 1_073_741_824, 2),
      "used_gb":  round(disk.used  / 1_073_741_824, 2),
      "free_gb":  round(disk.free  / 1_073_741_824, 2),
      "percent":  disk.percent,
    },
    "network": {
      "bytes_sent": net.bytes_sent,
      "bytes_recv": net.bytes_recv,
    },
  }
