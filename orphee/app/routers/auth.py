import asyncio
import math
from typing import Optional

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .. import config
from ..account import store as account_store
from ..auth import _FAIL_DELAY, create_token, get_user_by_username, require_auth, verify_password
from ..db import get_db
from ..http_errors import api_error
from ..job_store import db_get_active_jobs_for_user

router = APIRouter()


class LoginRequest(BaseModel):
  username: str
  password: str


async def find_login_user(conn: psycopg.AsyncConnection, identifier: str) -> Optional[dict]:
  """By identifier first; else, for something shaped like an address, by e-mail — only when exactly
  one account uses it (addresses are not unique in the database)."""
  user = await get_user_by_username(conn, identifier)
  if user or "@" not in identifier.strip()[1:]:
    return user
  async with conn.cursor() as cur:
    await cur.execute("SELECT * FROM orphee_users WHERE lower(email) = lower(%s) LIMIT 2", (identifier.strip(),))
    rows = await cur.fetchall()
  return rows[0] if len(rows) == 1 else None


@router.post("/login")
async def login(body: LoginRequest, request: Request, conn: psycopg.AsyncConnection = Depends(get_db)):
  """`username` also accepts the account's e-mail address. The answer's `username` is the account's
  real identifier: use it, not what was typed.

  After LOGIN_MAX_FAILURES wrong passwords on one account from one address:
  `429 LOGIN_TEMPORARILY_BLOCKED` `{retry_after_seconds}`, even with the right password."""
  user = await find_login_user(conn, body.username)
  # Per account AND address: somebody else cannot lock the owner out. An unknown identifier counts
  # the same way, so the answer does not tell whether an account exists.
  target = str(user["id"]) if user else body.username.strip().lower()
  client = request.client.host if request.client else None
  attempts = account_store.client_bucket("login", f"{client}|{target}")
  wait = await account_store.take_login_attempt(attempts)
  if wait is not None:
    blocked = api_error(429, "LOGIN_TEMPORARILY_BLOCKED",
                        f"Trop de mots de passe incorrects. Réessaie dans {math.ceil(wait / 60)} min.",
                        retry_after_seconds=wait)
    blocked.headers = {"Retry-After": str(wait)}
    raise blocked

  if not user or not verify_password(body.password, user["password_hash"]):
    await asyncio.sleep(_FAIL_DELAY)
    raise HTTPException(status_code=401, detail="Nom d'utilisateur ou mot de passe incorrect.")

  await account_store.clear_login_attempts(attempts)
  session = await account_store.create_session(str(user["id"]), request.headers.get("user-agent"), config.JWT_EXPIRE_HOURS)
  token = create_token(str(user["id"]), user["username"], user["token_version"], session)
  return {
    "access_token": token,
    "token_type":   "bearer",
    "username":     user["username"],
  }


@router.get("/me")
async def me(user: dict = Depends(require_auth)):
  user_id = str(user["id"])
  active = await db_get_active_jobs_for_user(user_id)

  return {
    "id":                     user_id,
    "username":               user["username"],
    "email":                  user.get("email"),
    "display_name":           user.get("display_name"),
    "password_changed_at":    user.get("password_changed_at"),
    "is_admin":               user["is_admin"],
    "features":               user["features"],
    "max_jobs":               user["max_jobs"],
    "total_videos_created":   user["total_videos_created"],
    "total_duration_seconds": user["total_duration_seconds"],
    "total_clips_used":       user["total_clips_used"],
    "active_jobs": [
      {"job_id": j["job_id"], "title": j["title"], "status": j["status"],
       "message": j.get("message"), "created_at": j["created_at"], "updated_at": j["updated_at"]}
      for j in active
    ],
  }
