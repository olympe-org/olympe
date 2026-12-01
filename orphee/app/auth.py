import asyncio
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext

from .config import DATABASE_URL, JWT_EXPIRE_HOURS, JWT_SECRET, SESSION_TOUCH_SECONDS
from .db import get_db

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
_bearer = HTTPBearer(auto_error=False)

_FAIL_DELAY = 1


# ── Users ─────────────────────────────────────────────────────────────────

async def get_user_by_username(conn: psycopg.AsyncConnection, username: str) -> dict | None:
  async with conn.cursor() as cur:
    await cur.execute("SELECT * FROM orphee_users WHERE username = %s", (username,))
    return await cur.fetchone()


async def get_user_by_id(conn: psycopg.AsyncConnection, user_id: str) -> dict | None:
  async with conn.cursor() as cur:
    await cur.execute("SELECT * FROM orphee_users WHERE id = %s", (user_id,))
    return await cur.fetchone()


def verify_password(plain: str, hashed: str) -> bool:
  return _pwd_context.verify(plain, hashed)

def hash_password(plain: str) -> str:
  return _pwd_context.hash(plain)


# ── JWT ───────────────────────────────────────────────────────────────────────

def create_token(user_id: str, username: str, token_version: int, session_id: str | None = None) -> str:
  expire = datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_HOURS)
  claims = {"sub": str(user_id), "username": username, "tv": token_version, "exp": expire}
  if session_id:
    claims["sid"] = session_id
  return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


async def session_is_open(conn: psycopg.AsyncConnection, user_id: str, session_id: str) -> bool:
  """True while the device is signed in; also notes it was seen (rewritten at most every
  SESSION_TOUCH_SECONDS)."""
  async with conn.cursor() as cur:
    await cur.execute(
      "SELECT last_seen_at < now() - make_interval(secs => %s) AS stale FROM orphee_sessions "
      "WHERE id::text = %s AND user_id = %s AND revoked_at IS NULL AND expires_at > now()",
      (SESSION_TOUCH_SECONDS, session_id, user_id))
    row = await cur.fetchone()
    if row is None:
      return False
    if row["stale"]:
      await cur.execute("UPDATE orphee_sessions SET last_seen_at = now() WHERE id::text = %s", (session_id,))
      await conn.commit()
  return True


async def optional_user(authorization: str | None) -> dict | None:
  """The signed-in user of a PUBLIC route, or None: a missing, wrong or ended token is simply
  anonymous (no error, no delay)."""
  scheme, _, token = (authorization or "").partition(" ")
  if scheme.lower() != "bearer" or not token:
    return None
  try:
    payload = jwt.decode(token.strip(), JWT_SECRET, algorithms=["HS256"])
    user_id, version, session_id = payload.get("sub"), payload.get("tv"), payload.get("sid")
    if not user_id or version is None:
      return None
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
      user = await get_user_by_id(conn, user_id)
      if not user or user["token_version"] != version:
        return None
      if session_id and not await session_is_open(conn, user_id, session_id):
        return None
    return dict(user)
  except Exception:  # noqa: BLE001 - the public page answers whatever the token is
    return None


# ── FastAPI dependency ────────────────────────────────────────────────────────

async def require_auth(
  credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
  conn: psycopg.AsyncConnection = Depends(get_db),
) -> dict:
  if not credentials:
    await asyncio.sleep(_FAIL_DELAY)
    raise HTTPException(status_code=401, detail="Token manquant. Connecte-toi via POST /auth/login.")

  try:
    payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=["HS256"])
    user_id: str = payload.get("sub")
    token_version: int = payload.get("tv")
    if not user_id or token_version is None:
      raise JWTError()
  except JWTError:
    await asyncio.sleep(_FAIL_DELAY)
    raise HTTPException(status_code=401, detail="Token invalide ou expiré.")

  user = await get_user_by_id(conn, user_id)
  if not user:
    await asyncio.sleep(_FAIL_DELAY)
    raise HTTPException(status_code=401, detail="Utilisateur introuvable.")

  if user["token_version"] != token_version:
    await asyncio.sleep(_FAIL_DELAY)
    raise HTTPException(status_code=401, detail="Token révoqué.")

  # A token issued before sessions existed has no `sid`: it stays valid until it expires.
  session_id = payload.get("sid")
  if session_id and not await session_is_open(conn, user_id, session_id):
    await asyncio.sleep(_FAIL_DELAY)
    raise HTTPException(status_code=401, detail="Session fermée. Reconnecte-toi.")

  return {**dict(user), "session_id": session_id}
