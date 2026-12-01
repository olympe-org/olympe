"""The life of a data archive: request → queued → preparing → ready (or failed) → expired.

Made by the worker through the task queue (a restart resumes it), behind the same disk reservation
as the other tasks. Only the owner can ask for it and download it; no administrator route exists."""
import errno
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from .. import config, pg, task_queue
from ..storage import fsops, paths, reservations
from . import emails, export_builder

QUEUE_NAME, TASK_TYPE, ENTITY_TYPE = "video", "data_export", "data_export"
QUEUED, PREPARING, READY, FAILED, EXPIRED = "queued", "preparing", "ready", "failed", "expired"
ACTIVE = (QUEUED, PREPARING)
MB = 1024 * 1024

ERRORS = {
  "EXPORT_FAILED": "L'archive n'a pas pu être préparée.",
  "EXPORT_DISK_FULL": "L'espace du serveur manque pour préparer l'archive.",
  "EXPORT_LEGACY_REQUEST": "Cette ancienne demande n'a pas été produite automatiquement.",
}


class Refused(Exception):
  def __init__(self, status: int, code: str, message: str, **extra):
    super().__init__(message)
    self.status, self.code, self.message, self.extra = status, code, message, extra


async def log(export_id: str, user_id: str, action: str) -> None:
  await pg.fetch_one("INSERT INTO orphee_data_export_events (export_id, user_id, action) VALUES (%s, %s, %s) RETURNING id",
                     (export_id, user_id, action))


def view(row: Optional[dict]) -> Optional[dict]:
  if row is None:
    return None
  code = row.get("error_code") if row["status"] == FAILED else None
  return {
    "id": str(row["id"]), "status": row["status"], "requested_at": row["requested_at"], "ready_at": row.get("ready_at"),
    "expires_at": row.get("expires_at"),
    "size_bytes": row.get("size_bytes") if row["status"] == READY else None,
    # No reliable estimate or percentage exists: they are not invented.
    "estimated_size_bytes": None, "progress": None,
    "error": {"code": code, "message": ERRORS.get(code, ERRORS["EXPORT_FAILED"]),
              "action": "Refais une demande."} if code else None,
  }


def remove_file(user_id: str, export_id: str) -> None:
  for path in (paths.export_path(user_id, export_id), paths.export_path(user_id, export_id) + ".part"):
    if os.path.exists(path):
      fsops.delete_quietly(path, "archive de données expirée, échouée ou remplacée")


async def _fail(export_id: str, user_id: str, code: str) -> None:
  row = await pg.fetch_one(
    "UPDATE orphee_data_exports SET status = 'failed', error_code = %s, handled_at = now() "
    "WHERE id = %s AND status IN ('queued', 'preparing') RETURNING id", (code, export_id))
  remove_file(user_id, export_id)
  if row is not None:
    await log(export_id, user_id, "failed")


async def refresh(row: dict) -> dict:
  """Brings a row in line with reality: a ready archive past its date is expired; a request whose
  task died, or that has waited too long (disk full), is failed so that it can be asked again."""
  now = datetime.now(timezone.utc)
  export_id, user_id = str(row["id"]), str(row["user_id"])
  if row["status"] == READY and row["expires_at"] is not None and row["expires_at"] <= now:
    await expire(export_id, user_id)
  elif row["status"] in ACTIVE:
    task = await task_queue.get_latest_task_for_entity(ENTITY_TYPE, export_id)
    waited = now - row["requested_at"]
    if task is None and waited > timedelta(minutes=5) or task is not None and task["status"] in ("failed", "cancelled"):
      await _fail(export_id, user_id, "EXPORT_FAILED")
    elif row["status"] == QUEUED and waited > timedelta(hours=config.DATA_EXPORT_MAX_WAIT_HOURS):
      if task is not None:
        await task_queue.cancel_task(str(task["id"]))
      await _fail(export_id, user_id, "EXPORT_DISK_FULL")
  else:
    return row
  return await pg.fetch_one("SELECT * FROM orphee_data_exports WHERE id = %s", (export_id,)) or row


async def expire(export_id: str, user_id: str) -> None:
  remove_file(user_id, export_id)
  row = await pg.fetch_one("UPDATE orphee_data_exports SET status = 'expired' WHERE id = %s AND status = 'ready' RETURNING id",
                           (export_id,))
  if row is not None:
    await log(export_id, user_id, "expired")


async def latest(user_id: str) -> Optional[dict]:
  row = await pg.fetch_one(
    "SELECT * FROM orphee_data_exports WHERE user_id = %s ORDER BY requested_at DESC LIMIT 1", (user_id,))
  return await refresh(row) if row else None


async def request(user: dict) -> dict:
  """A new archive for this account (the password was checked by the route)."""
  user_id = str(user["id"])
  current = await latest(user_id)                       # settles a dead or expired one first
  async with pg.transaction() as conn:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"data-export:{user_id}",))
    counts = await (await conn.execute(
      "SELECT count(*) FILTER (WHERE status IN ('queued', 'preparing'))::int AS active,"
      " count(*) FILTER (WHERE requested_at > now() - interval '24 hours' AND legacy_status IS NULL)::int AS today,"
      " max(ready_at) AS last_ready FROM orphee_data_exports WHERE user_id = %s", (user_id,))).fetchone()
    if counts["active"]:
      raise Refused(409, "DATA_EXPORT_ALREADY_REQUESTED", "Une archive est déjà en préparation.")
    if counts["today"] >= config.DATA_EXPORT_MAX_PER_DAY:
      raise Refused(429, "DATA_EXPORT_TOO_SOON", "Trop de demandes d'archive aujourd'hui. Réessaie demain.")
    if counts["last_ready"] is not None:
      retry_at = counts["last_ready"] + timedelta(hours=config.DATA_EXPORT_MIN_INTERVAL_HOURS)
      if retry_at > datetime.now(timezone.utc):
        raise Refused(429, "DATA_EXPORT_TOO_SOON", "Une archive vient d'être préparée.", retry_at=retry_at.isoformat())
    created = await (await conn.execute(
      "INSERT INTO orphee_data_exports (user_id, status) VALUES (%s, 'queued') RETURNING *", (user_id,))).fetchone()
  export_id = str(created["id"])
  await log(export_id, user_id, "requested")
  try:
    await task_queue.enqueue_task(TASK_TYPE, QUEUE_NAME, user_id, {"export_id": export_id, "user_id": user_id},
                                  ENTITY_TYPE, export_id, max_attempts=config.DATA_EXPORT_MAX_ATTEMPTS)
  except Exception:
    await _fail(export_id, user_id, "EXPORT_FAILED")
    raise
  if user.get("email"):
    try:
      await emails.send_export_requested(user["email"], user["username"])
    except Exception as e:  # the request stands even if the mail cannot leave
      print(f"[export] mail de demande non envoyé : {e}")
  del current
  return await pg.fetch_one("SELECT * FROM orphee_data_exports WHERE id = %s", (export_id,))


# ── Worker ───────────────────────────────────────────────────────────────────

async def handle_data_export(task: dict, lease: task_queue.TaskLease) -> None:
  export_id, user_id = task["payload"]["export_id"], task["payload"]["user_id"]
  # No room: the task waits in the queue (no attempt consumed), the request stays `queued`.
  async with reservations.reservation(lease, reservations.KIND_EXPORT, config.DATA_EXPORT_RESERVED_MB * MB):
    await _prepare(export_id, user_id, final=task["attempt"] >= task["max_attempts"])


async def _prepare(export_id: str, user_id: str, final: bool) -> None:
  # `preparing` too: a restarted worker takes over its own interrupted request.
  started = await pg.fetch_one(
    "UPDATE orphee_data_exports SET status = 'preparing' WHERE id = %s AND user_id = %s "
    "AND status IN ('queued', 'preparing') RETURNING id", (export_id, user_id))
  if started is None:
    return                                       # cancelled, failed or the account is gone
  target = paths.export_path(user_id, export_id)
  partial = target + ".part"
  try:
    fsops.ensure_dir(os.path.dirname(target))
    await export_builder.build(user_id, partial)
    os.replace(partial, target)
    row = await pg.fetch_one(
      "UPDATE orphee_data_exports SET status = 'ready', ready_at = now(), handled_at = now(), size_bytes = %s, "
      "expires_at = now() + make_interval(days => %s) WHERE id = %s AND status = 'preparing' RETURNING id",
      (os.path.getsize(target), config.DATA_EXPORT_TTL_DAYS, export_id))
  except Exception as e:
    print(f"[export] préparation échouée export={export_id} : {type(e).__name__}: {e}")
    remove_file(user_id, export_id)
    full = isinstance(e, OSError) and e.errno == errno.ENOSPC
    if final:
      await _fail(export_id, user_id, "EXPORT_DISK_FULL" if full else "EXPORT_FAILED")
    else:
      await pg.fetch_one("UPDATE orphee_data_exports SET status = 'queued' WHERE id = %s AND status = 'preparing' RETURNING id",
                         (export_id,))
    raise task_queue.TaskBusinessFailure("Préparation de l'archive échouée.", error_kind=task_queue.TRANSIENT)
  if row is None:                                # the account was deleted while we were writing
    remove_file(user_id, export_id)
    return
  # Only now: the previous archive of this account goes.
  for old in await pg.fetch_all("SELECT id FROM orphee_data_exports WHERE user_id = %s AND status = 'ready' AND id <> %s",
                                (user_id, export_id)):
    await expire(str(old["id"]), user_id)
  await log(export_id, user_id, "prepared")
  account = await pg.fetch_one("SELECT username, email FROM orphee_users WHERE id = %s", (user_id,))
  if account and account["email"]:
    try:
      await emails.send_export_ready(account["email"], account["username"], config.DATA_EXPORT_TTL_DAYS)
    except Exception as e:
      print(f"[export] mail « archive prête » non envoyé : {e}")


TASK_HANDLERS = {TASK_TYPE: handle_data_export}


# ── Cleaning (storage/cleaner.py) ────────────────────────────────────────────

async def cleanup() -> int:
  """Expires what is due, settles dead requests, and removes any file no ready or running request owns."""
  handled = 0
  for row in await pg.fetch_all(
      "SELECT * FROM orphee_data_exports WHERE status IN ('queued', 'preparing') "
      "OR status = 'ready' AND expires_at <= now()"):
    handled += (await refresh(row))["status"] != row["status"]
  root = paths.exports_root()
  if not os.path.isdir(root):
    return handled
  for user_folder in os.listdir(root):
    folder = os.path.join(root, user_folder)
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
      export_id = name.split(".")[0]
      owner = await pg.fetch_one(
        "SELECT 1 AS ok FROM orphee_data_exports WHERE id::text = %s AND user_id::text = %s "
        "AND status IN ('preparing', 'ready')", (export_id, user_folder))
      if owner is None:
        fsops.delete_quietly(os.path.join(folder, name), "archive de données sans demande en cours")
        handled += 1
    if os.path.isdir(folder) and not os.listdir(folder):
      os.rmdir(folder)
  return handled
