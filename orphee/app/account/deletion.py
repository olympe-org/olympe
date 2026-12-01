"""Deletion of an account — asked by its owner or by an administrator, one single path. Immediate.

In ONE transaction: the general statistics are added to anonymous monthly totals, what the database
would not remove by itself is removed (access request, rate-limit counters), the proof is written,
and the account row is erased (everything attached to it goes with it, in cascade). The files are
removed after: a folder that could not be removed is tried again by the storage cleaner.

Kept: the anonymous totals and the global AI cost log, the proof (old identifier, date, user or
admin), the journals of administrators' access and of data archives (identifiers only)."""
import os
from typing import Optional

from .. import pg
from ..storage import fsops, paths
from . import stats_archive

BY_USER, BY_ADMIN = "user", "admin"
_BUSY = """
  SELECT count(*)::int AS n FROM orphee_tasks WHERE user_id = %s AND status IN ('queued', 'leased', 'running')
    AND task_type <> 'data_export'   -- an archive being made never blocks the deletion: it goes with the account
"""
# The rate-limit buckets named after an account (the others hold a hashed network address).
_ACCOUNT_BUCKETS = ("reset-account", "email-change", "export-password")


class AccountBusy(Exception):
  pass


class AccountNotFound(Exception):
  pass


async def delete_account(user_id: str, deleted_by: str = BY_USER, admin_id: Optional[str] = None) -> None:
  async with pg.transaction() as conn:
    account = await (await conn.execute("SELECT id, email FROM orphee_users WHERE id = %s FOR UPDATE", (user_id,))).fetchone()
    if account is None:
      raise AccountNotFound()
    user_id = str(account["id"])
    if (await (await conn.execute(_BUSY, (user_id,))).fetchone())["n"]:
      raise AccountBusy()
    renders = await (await conn.execute("SELECT id FROM orphee_montage_renders WHERE user_id = %s", (user_id,))).fetchall()
    sources = await (await conn.execute("SELECT id FROM orphee_clipper_sources WHERE user_id = %s", (user_id,))).fetchall()

    await stats_archive.keep_statistics(conn, user_id)

    if account["email"]:
      # Unless another account uses the same address.
      await conn.execute(
        "DELETE FROM orphee_access_requests WHERE lower(email) = lower(%(email)s) AND NOT EXISTS "
        "(SELECT 1 FROM orphee_users WHERE lower(email) = lower(%(email)s) AND id <> %(user)s)",
        {"email": account["email"], "user": user_id})
    await conn.execute("DELETE FROM orphee_rate_events WHERE bucket = ANY(%s)",
                       ([f"{kind}:{user_id}" for kind in _ACCOUNT_BUCKETS],))
    await conn.execute("INSERT INTO orphee_deleted_accounts (user_id, deleted_by) VALUES (%s, %s)", (user_id, deleted_by))
    if admin_id is not None:
      await conn.execute(
        "INSERT INTO orphee_admin_access_log (admin_user_id, user_id, action) VALUES (%s, %s, 'accounts.delete')",
        (admin_id, user_id))
    await conn.execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))

  folders = [paths.user_jobs_dir(user_id), os.path.join(paths.exports_root(), user_id)]  # the archive is destroyed
  folders += [os.path.dirname(paths.render_final_path(str(r["id"]))) for r in renders]
  folders += [paths.source_dir(str(s["id"])) for s in sources]
  for folder in folders:
    fsops.delete_quietly(folder, "compte supprimé")


async def remove_leftover_folders() -> int:
  """Download folders of ERASED accounts that are still on disk (a removal failed). Only an
  identifier listed in the proof table is touched: an unknown folder is never guessed to be one.
  (Sources and renders are covered by the orphan cleaning, archives by their own.)"""
  root = paths.jobs_root()
  if not os.path.isdir(root):
    return 0
  names = os.listdir(root)
  gone = await pg.fetch_all(
    "SELECT user_id::text AS id FROM orphee_deleted_accounts d WHERE d.user_id::text = ANY(%s) "
    "AND NOT EXISTS (SELECT 1 FROM orphee_users u WHERE u.id = d.user_id)", (names,))
  for row in gone:
    fsops.delete_quietly(os.path.join(root, row["id"]), "reste d'un compte supprimé")
  return len(gone)
