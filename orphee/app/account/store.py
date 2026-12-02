"""Database of the account: sessions, single-use links, access requests, rate limits, exports."""
import hashlib
import secrets
import uuid
from typing import Optional

from .. import config, pg


def hash_token(token: str) -> str:
  return hashlib.sha256(token.encode()).hexdigest()


def client_bucket(kind: str, client: Optional[str]) -> str:
  """A rate-limit bucket for a caller: the address is hashed with the server secret, never stored."""
  digest = hashlib.sha256(f"{config.JWT_SECRET}:{client or 'unknown'}".encode()).hexdigest()[:32]
  return f"{kind}:{digest}"


async def hit_rate_limit(bucket: str, limit: int, window_seconds: int = 3600) -> bool:
  """Records an attempt and returns True when it is over the limit (counted under a lock)."""
  async with pg.transaction() as conn:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (bucket,))
    await conn.execute("DELETE FROM orphee_rate_events WHERE bucket = %s AND created_at < now() - make_interval(secs => %s)",
                       (bucket, window_seconds))
    cursor = await conn.execute("SELECT count(*) AS n FROM orphee_rate_events WHERE bucket = %s", (bucket,))
    if (await cursor.fetchone())["n"] >= limit:
      return True
    await conn.execute("INSERT INTO orphee_rate_events (bucket) VALUES (%s)", (bucket,))
  return False


async def take_login_attempt(bucket: str) -> Optional[int]:
  """Counts a login attempt BEFORE its password is checked (so attempts sent at the same time
  cannot all pass): None when it may go on, else the seconds left to wait. A successful login
  forgets the series (`clear_login_attempts`), and so does a pause without any new attempt. An
  attempt refused here is not counted: it never makes the pause longer."""
  pause = config.LOGIN_PAUSE_SECONDS
  async with pg.transaction() as conn:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (bucket,))
    row = await (await conn.execute(
      "SELECT count(*)::int AS n, ceil(%s - extract(epoch FROM clock_timestamp() - max(created_at)))::int AS wait "
      "FROM orphee_rate_events WHERE bucket = %s", (pause, bucket))).fetchone()
    if row["n"] and row["wait"] <= 0:
      await conn.execute("DELETE FROM orphee_rate_events WHERE bucket = %s", (bucket,))
    elif row["n"] >= config.LOGIN_MAX_FAILURES:
      return row["wait"]
    await conn.execute("INSERT INTO orphee_rate_events (bucket, created_at) VALUES (%s, clock_timestamp())", (bucket,))
  return None


async def clear_login_attempts(bucket: str) -> None:
  async with pg.transaction() as conn:
    await conn.execute("DELETE FROM orphee_rate_events WHERE bucket = %s", (bucket,))


async def purge_old_rate_events() -> None:
  """No counting window is longer than an hour: anything older than a day is dead weight."""
  async with pg.transaction() as conn:
    await conn.execute("DELETE FROM orphee_rate_events WHERE created_at < now() - interval '1 day'")


# ── Access requests ──────────────────────────────────────────────────────────

async def add_access_request(email: str, link: Optional[str]) -> Optional[dict]:
  """The new row, or None when this address already asked."""
  return await pg.fetch_one(
    "INSERT INTO orphee_access_requests (email, link) VALUES (%s, %s) ON CONFLICT DO NOTHING "
    "RETURNING email, requested_at", (email, link))


async def list_access_requests(limit: int, offset: int) -> tuple[list[dict], int]:
  rows = await pg.fetch_all(
    "SELECT id, email, link, requested_at FROM orphee_access_requests ORDER BY requested_at DESC, id LIMIT %s OFFSET %s",
    (limit, offset))
  return rows, (await pg.fetch_one("SELECT count(*)::int AS n FROM orphee_access_requests"))["n"]


async def delete_access_request(request_id: str) -> bool:
  """Removes one request (admin). False when it does not exist; an id that is not a UUID does not exist."""
  try:
    uuid.UUID(str(request_id))
  except ValueError:
    return False
  row = await pg.fetch_one("DELETE FROM orphee_access_requests WHERE id = %s RETURNING id", (request_id,))
  return row is not None


# ── Sessions ─────────────────────────────────────────────────────────────────

async def create_session(user_id: str, user_agent: Optional[str], hours: int) -> str:
  row = await pg.fetch_one(
    "INSERT INTO orphee_sessions (user_id, user_agent, expires_at) VALUES (%s, %s, now() + make_interval(hours => %s)) "
    "RETURNING id", (user_id, (user_agent or "")[:300] or None, hours))
  return str(row["id"])


async def list_sessions(user_id: str) -> list[dict]:
  return await pg.fetch_all(
    "SELECT id, user_agent, created_at, last_seen_at FROM orphee_sessions "
    "WHERE user_id = %s AND revoked_at IS NULL AND expires_at > now() ORDER BY last_seen_at DESC", (user_id,))


async def revoke_session(user_id: str, session_id: str) -> bool:
  row = await pg.fetch_one(
    "UPDATE orphee_sessions SET revoked_at = now() WHERE id = %s AND user_id = %s AND revoked_at IS NULL RETURNING id",
    (session_id, user_id))
  return row is not None


async def end_all_sessions(conn, user_id: str) -> int:
  """Signs every device out: the token version moves (every token and media link dies at once).
  Returns the new version. Runs inside the caller's transaction."""
  await conn.execute("UPDATE orphee_sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL", (user_id,))
  cursor = await conn.execute(
    "UPDATE orphee_users SET token_version = token_version + 1 WHERE id = %s RETURNING token_version", (user_id,))
  return (await cursor.fetchone())["token_version"]


# ── Single-use links ─────────────────────────────────────────────────────────

async def create_link_token(user_id: str, kind: str, ttl_minutes: int, new_email: Optional[str] = None) -> str:
  """A new token; the previous unused ones of the same kind stop working."""
  token = secrets.token_urlsafe(32)
  async with pg.transaction() as conn:
    await conn.execute("UPDATE orphee_account_tokens SET used_at = now() WHERE user_id = %s AND kind = %s AND used_at IS NULL",
                       (user_id, kind))
    await conn.execute(
      "INSERT INTO orphee_account_tokens (user_id, kind, token_hash, new_email, expires_at) "
      "VALUES (%s, %s, %s, %s, now() + make_interval(mins => %s))",
      (user_id, kind, hash_token(token), new_email, ttl_minutes))
  return token


async def consume_link_token(conn, token: str, kind: str) -> Optional[dict]:
  """Marks the token used and returns its row, atomically: a second use finds nothing."""
  cursor = await conn.execute(
    "UPDATE orphee_account_tokens SET used_at = now() "
    "WHERE token_hash = %s AND kind = %s AND used_at IS NULL AND expires_at > now() RETURNING user_id, new_email",
    (hash_token(token), kind))
  return await cursor.fetchone()


async def users_by_email(email: str) -> list[dict]:
  return await pg.fetch_all("SELECT * FROM orphee_users WHERE lower(email) = lower(%s)", (email,))
