"""Ageing out of technical TRACES (never of an account's data). Run by the periodic cleaner.

Everything below is a journal or a short-lived technical row. Nothing here holds a project, an analysis,
a setting, a credit, a share link, a monthly total or the trace of an account deletion
(`orphee_deleted_accounts`): those stay until the account is deleted. See docs/conservation.md."""
from . import config, pg

# (label, SQL): each statement receives the cutoff date as its only parameter.
TRACES: list[tuple[str, str]] = [
  ("journal des accès administrateur",
   "DELETE FROM orphee_admin_access_log WHERE created_at < %s"),
  ("journal des réglages globaux",
   "DELETE FROM orphee_admin_settings_audit WHERE changed_at < %s"),
  ("événements des archives de données",
   "DELETE FROM orphee_data_export_events WHERE created_at < %s"),
  # Used or expired links only: a link still waiting is never removed.
  ("liens de mail utilisés ou expirés",
   "DELETE FROM orphee_account_tokens WHERE created_at < %s AND (used_at IS NOT NULL OR expires_at < now())"),
  # Closed devices only (revoked or expired); the end date decides, not the creation date.
  ("appareils déconnectés ou expirés",
   "DELETE FROM orphee_sessions WHERE LEAST(COALESCE(revoked_at, expires_at), expires_at) < %s"),
  ("journal des recherches YouTube",
   "DELETE FROM orphee_youtube_search_log WHERE created_at < %s"),
  # A request that became an account (an account uses the same address) is kept.
  ("demandes d'accès sans compte",
   "DELETE FROM orphee_access_requests r WHERE r.requested_at < %s AND NOT EXISTS "
   "(SELECT 1 FROM orphee_users u WHERE lower(u.email) = lower(r.email))"),
]


async def purge_traces() -> dict[str, int]:
  """Deletes the traces older than TRACE_RETENTION_DAYS. Returns the number of rows removed per kind.
  One transaction per kind: a failure on one does not hold back the others (the error is raised at the end)."""
  days = config.TRACE_RETENTION_DAYS
  if days <= 0:
    return {}
  removed: dict[str, int] = {}
  first_error: Exception | None = None
  for label, sql in TRACES:
    try:
      async with pg.transaction() as conn:
        cursor = await conn.execute("SELECT now() - make_interval(days => %s) AS cutoff", (days,))
        cutoff = (await cursor.fetchone())["cutoff"]
        removed[label] = (await conn.execute(sql, (cutoff,))).rowcount
    except Exception as e:  # noqa: BLE001
      print(f"[traces] {label} : purge impossible : {e!r}")
      first_error = first_error or e
  if first_error is not None:
    raise first_error
  return removed
