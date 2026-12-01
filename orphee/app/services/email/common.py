"""Recipients, templates and formatting shared by every e-mail."""
import asyncio
import html
import os
from datetime import datetime, timezone

import psycopg
import resend
from psycopg.rows import dict_row
from ... import user_settings
from ...config import APP_URL, DATABASE_URL, RESEND_API_KEY, RESEND_FROM


_TMPL_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")


async def deliver(to: list[str], subject: str, body_html: str) -> None:
  """The only call to the mail provider. Callers check RESEND_API_KEY first (empty = nothing is sent)."""
  resend.api_key = RESEND_API_KEY
  message = {"from": RESEND_FROM, "to": to, "subject": subject, "html": body_html}
  await asyncio.to_thread(resend.Emails.send, message)


def _load_template(name: str, **kwargs) -> str:
  with open(os.path.join(_TMPL_DIR, name), encoding="utf-8") as f:
    out = f.read()
  for key, value in kwargs.items():
    out = out.replace(f"{{{{{key}}}}}", html.escape(str(value)))
  return out


async def _recipient(user_id: str, notification: str) -> str | None:
  """The account's address — None when it turned that kind of mail off."""
  if not await user_settings.wants_notification(user_id, notification):
    return None
  return await _get_user_email(user_id)


async def _get_user_email(user_id: str) -> str | None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT email FROM orphee_users WHERE id = %s", (user_id,))
      row = await cur.fetchone()
  return row["email"] if row and row.get("email") else None


async def _get_admin_emails() -> list[str]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT email FROM orphee_users WHERE is_admin = TRUE AND email IS NOT NULL")
      rows = await cur.fetchall()
  return [r["email"] for r in rows]


def _fmt_duration(seconds: int) -> str:
  if seconds < 60:
    return f"{seconds}s"
  m, s = divmod(seconds, 60)
  return f"{m}m {s:02d}s" if s else f"{m}m"


def _fmt_size(size_bytes: int | None) -> str:
  if not size_bytes:
    return ""
  if size_bytes < 1024:
    return f"{size_bytes} o"
  if size_bytes < 1024 ** 2:
    return f"{size_bytes / 1024:.1f} Ko"
  if size_bytes < 1024 ** 3:
    return f"{size_bytes / 1024 ** 2:.1f} Mo"
  return f"{size_bytes / 1024 ** 3:.2f} Go"


def _clipper_wrap(title: str, body_html: str) -> str:
  return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8" /></head>
<body style="font-family:sans-serif;background:#0b0b0f;color:#eee;padding:24px;">
  <h2 style="color:#fff;">{html.escape(title)}</h2>
  {body_html}
  <p style="margin-top:24px;"><a href="{APP_URL}" style="color:#8ab4ff;">{APP_URL}</a></p>
</body></html>"""


def _fmt_date_fr(value: datetime) -> str:
  return value.astimezone(timezone.utc).strftime("%d/%m/%Y")
