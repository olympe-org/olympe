"""Petites aides de requête PostgreSQL (une connexion courte par appel,
lignes en dict) partagées par les stores récents."""
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

import psycopg
from psycopg.rows import dict_row

from .config import DATABASE_URL


async def fetch_one(query: str, params: tuple | dict = ()) -> Optional[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(query, params)
      row = await cur.fetchone() if cur.description else None
    await conn.commit()
  return dict(row) if row else None


async def fetch_all(query: str, params: tuple | dict = ()) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(query, params)
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


def contains_pattern(text: str) -> str:
  """An ILIKE pattern matching `text` anywhere, with the LIKE wildcards of `text` escaped."""
  escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
  return f"%{escaped}%"


@asynccontextmanager
async def transaction() -> AsyncIterator[psycopg.AsyncConnection]:
  """Several atomic queries on one connection (rows as dicts): committed on a normal exit, rolled back if an exception crosses the block."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    yield conn
