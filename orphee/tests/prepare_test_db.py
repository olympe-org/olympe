"""Recreates the dedicated test database and prints its URL (used by scripts/run_tests.sh).

The suite wipes whole tables (costs, spending caps, exports, tasks…): it never runs on the application's
database. The test database is `<name of DATABASE_URL>_test`, dropped and rebuilt from athena/initdb.
"""
import os
import pathlib
import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

INITDB = pathlib.Path(__file__).resolve().parents[2] / "athena" / "initdb"


def as_test_url(url: str) -> str:
  parts = urlsplit(url)
  name = parts.path.lstrip("/")
  if not parts.scheme or not name:
    raise SystemExit("DATABASE_URL doit être une URL qui nomme une base (postgresql://…/nom).")
  return url if name.endswith("_test") else urlunsplit(parts._replace(path=f"/{name}_test"))


def main() -> None:
  source = os.environ["DATABASE_URL"]
  target = as_test_url(source)
  if target == source:
    raise SystemExit("DATABASE_URL désigne déjà une base de test : rien n'est recréé.")
  scripts = sorted(INITDB.glob("*.sql"))
  if not scripts:
    raise SystemExit(f"Aucune migration dans {INITDB}.")
  name = sql.Identifier(urlsplit(target).path.lstrip("/"))
  with psycopg.connect(source, autocommit=True) as conn:
    conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
    conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
  for script in scripts:
    try:
      with psycopg.connect(target, autocommit=True) as conn:
        conn.execute(script.read_text())
    except psycopg.Error as e:
      raise SystemExit(f"Migration {script.name} refusée : {e}")
  print(f"base de test prête ({len(scripts)} migrations)", file=sys.stderr)
  print(target)


if __name__ == "__main__":
  main()
