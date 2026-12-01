"""Versioned admin settings with an audit log: one generic mechanism for every setting.

A `setting_key` is never overwritten or deleted: each change adds a version (`set_value`), and a
rollback (`rollback_to_version`) adds a new version copying an earlier one. The current value is the
latest version whose `effective_from` has passed, which also gives "the price in force at call
time" through `as_of`.

get_effective(key, env_fallback) returns the database value if an admin ever set the key, else the
caller's fallback from config.py."""
import time
from datetime import datetime, timezone
from typing import Any, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import DATABASE_URL, SETTINGS_CACHE_TTL_SECONDS

# Short cache per process: a process sees its own write at once, the others within the TTL.
# Only "current" reads are cached; reads at a past date never are.
_cache: dict[str, tuple[float, Any]] = {}


def _cache_get(key: str) -> tuple[bool, Any]:
  entry = _cache.get(key)
  if entry is None:
    return False, None
  expires_at, value = entry
  if time.monotonic() > expires_at:
    del _cache[key]
    return False, None
  return True, value


def _cache_set(key: str, value: Any) -> None:
  _cache[key] = (time.monotonic() + SETTINGS_CACHE_TTL_SECONDS, value)


def _cache_invalidate(key: str) -> None:
  _cache.pop(key, None)


async def get_current_row(setting_key: str, as_of: Optional[datetime] = None) -> Optional[dict]:
  """Version in force at `as_of` (now if omitted), or None if no admin ever set the key."""
  use_cache = as_of is None
  if use_cache:
    hit, cached = _cache_get(setting_key)
    if hit:
      return cached

  as_of = as_of or datetime.now(timezone.utc)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_admin_settings WHERE setting_key = %s AND effective_from <= %s "
        "ORDER BY effective_from DESC, version DESC LIMIT 1",
        (setting_key, as_of),
      )
      row = await cur.fetchone()
  result = dict(row) if row else None
  if use_cache:
    _cache_set(setting_key, result)
  return result


async def get_effective(setting_key: str, env_fallback: Any, as_of: Optional[datetime] = None) -> Any:
  """Value to use now (or at `as_of`): the database one if ever set, else `env_fallback`."""
  row = await get_current_row(setting_key, as_of)
  return row["value"] if row is not None else env_fallback


async def set_value(setting_key: str, value: Any, admin_user_id: str, effective_from: Optional[datetime] = None) -> int:
  """Adds a version, never updates one. The audit entry is written in the SAME transaction, so it
  cannot drift from the versions."""
  before = await get_current_row(setting_key)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT coalesce(max(version), 0) AS v FROM orphee_admin_settings WHERE setting_key = %s", (setting_key,))
      next_version = (await cur.fetchone())["v"] + 1
      await cur.execute(
        "INSERT INTO orphee_admin_settings (setting_key, version, value, effective_from, created_by) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING version",
        (setting_key, next_version, Jsonb(value), effective_from or datetime.now(timezone.utc), admin_user_id),
      )
      await cur.execute(
        "INSERT INTO orphee_admin_settings_audit (setting_key, action, before_value, after_value, changed_by) "
        "VALUES (%s, 'set', %s, %s, %s)",
        (setting_key, Jsonb(before["value"]) if before else None, Jsonb(value), admin_user_id),
      )
    await conn.commit()
  _cache_invalidate(setting_key)
  return next_version


async def rollback_to_version(setting_key: str, target_version: int, admin_user_id: str) -> int:
  """Adds a new version copying `target_version`. ValueError if it does not exist."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT value FROM orphee_admin_settings WHERE setting_key = %s AND version = %s", (setting_key, target_version),
      )
      target = await cur.fetchone()
  if target is None:
    raise ValueError(f"Version {target_version} introuvable pour '{setting_key}'.")

  before = await get_current_row(setting_key)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT coalesce(max(version), 0) AS v FROM orphee_admin_settings WHERE setting_key = %s", (setting_key,))
      next_version = (await cur.fetchone())["v"] + 1
      await cur.execute(
        "INSERT INTO orphee_admin_settings (setting_key, version, value, effective_from, created_by) "
        "VALUES (%s, %s, %s, now(), %s)",
        (setting_key, next_version, Jsonb(target["value"]), admin_user_id),
      )
      await cur.execute(
        "INSERT INTO orphee_admin_settings_audit (setting_key, action, before_value, after_value, changed_by) "
        "VALUES (%s, 'rollback', %s, %s, %s)",
        (setting_key, Jsonb(before["value"]) if before else None, Jsonb(target["value"]), admin_user_id),
      )
    await conn.commit()
  _cache_invalidate(setting_key)
  return next_version


async def list_versions(setting_key: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT version, value, effective_from, created_by, created_at FROM orphee_admin_settings "
        "WHERE setting_key = %s ORDER BY version DESC",
        (setting_key,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def get_audit_log(setting_key: Optional[str] = None, limit: int = 100) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if setting_key:
        await cur.execute(
          "SELECT * FROM orphee_admin_settings_audit WHERE setting_key = %s ORDER BY changed_at DESC LIMIT %s",
          (setting_key, limit),
        )
      else:
        await cur.execute("SELECT * FROM orphee_admin_settings_audit ORDER BY changed_at DESC LIMIT %s", (limit,))
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def write_audit(setting_key: str, after_value: Any, admin_user_id: str) -> None:
  """Audit entry for an admin action that is not a setting change (a storage purge, for instance).
  action='set' because the table only allows set and rollback; the key and JSON value describe it."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_admin_settings_audit (setting_key, action, before_value, after_value, changed_by) "
      "VALUES (%s, 'set', NULL, %s, %s)",
      (setting_key, Jsonb(after_value), admin_user_id),
    )
    await conn.commit()
