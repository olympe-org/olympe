"""Delivery and recipients, shared by every e-mail."""
import asyncio

import psycopg
import resend
from psycopg.rows import dict_row
from ... import user_settings
from ...config import DATABASE_URL, RESEND_API_KEY, RESEND_FROM, RESEND_REPLY_TO


async def deliver(to: list[str], subject: str, body_html: str) -> None:
  """The only call to the mail provider. Callers check RESEND_API_KEY first (empty = nothing is sent)."""
  resend.api_key = RESEND_API_KEY
  # `reply_to`: the sender address is not a mailbox, so replies must go somewhere else.
  message = {"from": RESEND_FROM, "to": to, "subject": subject, "html": body_html, "reply_to": RESEND_REPLY_TO}
  await asyncio.to_thread(resend.Emails.send, message)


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
