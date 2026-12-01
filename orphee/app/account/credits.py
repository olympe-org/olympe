"""Credit history: one row per change, written in the SAME transaction as the change itself."""
from datetime import datetime
from typing import Optional

from .. import pg

ACTION_LABELS = {"analysis": "Analyse Clips IA", "bonus_grant": "Crédits ajoutés", "bonus_removal": "Crédits retirés"}


async def record_movement(cur, user_id: str, action: str, credits: int, balance_after: int,
                          source_id: Optional[str] = None) -> None:
  """`cur` belongs to the transaction that moves the credits."""
  await cur.execute(
    "INSERT INTO orphee_credit_movements (user_id, action, credits, balance_after, source_id) "
    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
    (user_id, action, credits, balance_after, source_id))


async def list_movements(user_id: str, limit: Optional[int], offset: int = 0) -> tuple[list[dict], int]:
  rows = await pg.fetch_all(
    "SELECT m.id, m.action, m.credits, m.balance_after, m.source_id, s.title AS source_title, m.created_at "
    "FROM orphee_credit_movements m LEFT JOIN orphee_clipper_sources s ON s.id = m.source_id "
    "WHERE m.user_id = %s ORDER BY m.created_at DESC, m.id LIMIT %s OFFSET %s", (user_id, limit, offset))
  total = await pg.fetch_one("SELECT count(*)::int AS n FROM orphee_credit_movements WHERE user_id = %s", (user_id,))
  return rows, total["n"]


def movement_view(row: dict) -> dict:
  return {
    "id": str(row["id"]), "action": row["action"], "label": ACTION_LABELS.get(row["action"], row["action"]),
    "detail": row.get("source_title"), "credits": row["credits"], "balance_after": row["balance_after"],
    "created_at": row["created_at"],
  }


def _csv_cell(value) -> str:
  text = "" if value is None else str(value)
  if text[:1] in ("=", "+", "-", "@", "\t", "\r") and not text.lstrip("-").isdigit():
    text = "'" + text                          # a title never runs as a spreadsheet formula
  return '"' + text.replace('"', '""') + '"'


def to_csv(rows: list[dict]) -> str:
  """UTF-8 with BOM and ";" separator: opens as is in a French spreadsheet."""
  lines = [";".join(_csv_cell(h) for h in ("Date", "Action", "Détail", "Crédits", "Solde après"))]
  for row in rows:
    view = movement_view(row)
    when: datetime = view["created_at"]
    lines.append(";".join(_csv_cell(v) for v in (
      when.isoformat(timespec="seconds"), view["label"], view["detail"], view["credits"], view["balance_after"])))
  return "﻿" + "\r\n".join(lines) + "\r\n"
