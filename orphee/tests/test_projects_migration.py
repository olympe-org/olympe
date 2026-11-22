"""Migrations 79 to 84: additive and idempotent (applied by hand in production). A static check of the SQL
(no database), plus, when the test database has them, a check that the schema is in place."""
import os
import re

import pytest

INITDB = os.path.join(os.path.dirname(__file__), "..", "..", "athena", "initdb")
MIGRATIONS = ("79_orphee_projects.sql", "80_orphee_video_pins_shares.sql", "81_orphee_user_settings.sql",
              "82_orphee_youtube_search.sql", "83_orphee_publication_edits.sql", "84_orphee_projects_furthest_step.sql")
INITDB_DOWN = os.path.join(os.path.dirname(__file__), "..", "..", "athena", "initdb_down")


def _sql(name: str) -> str:
  path = os.path.join(INITDB, name)
  if not os.path.isfile(path):
    pytest.skip("Migrations absentes de cette image (elles vivent dans athena/initdb).")
  with open(path, encoding="utf-8") as f:
    return re.sub(r"--[^\n]*", "", f.read())      # without the comments


@pytest.mark.parametrize("name", MIGRATIONS)
def test_a_migration_only_adds_and_can_be_replayed(name):
  sql = _sql(name)
  for forbidden in (r"\bDROP\s+(TABLE|COLUMN|INDEX|CONSTRAINT)\b", r"\bDELETE\s+FROM\b", r"\bTRUNCATE\b",
                    r"\bALTER\s+TABLE\s+\w+\s+(DROP|RENAME)\b", r"\bUPDATE\s+\w+\s+SET\b"):
    assert not re.search(forbidden, sql, re.IGNORECASE), f"{name} : {forbidden}"
  for statement in re.findall(r"CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX)\s+(?!IF NOT EXISTS)", sql, re.IGNORECASE):
    raise AssertionError(f"{name} : CREATE sans IF NOT EXISTS ({statement!r})")
  for statement in re.findall(r"ADD\s+COLUMN\s+(?!IF NOT EXISTS)", sql, re.IGNORECASE):
    raise AssertionError(f"{name} : ADD COLUMN sans IF NOT EXISTS")
  # Triggers are recreated cleanly: a DROP TRIGGER IF EXISTS precedes every CREATE TRIGGER.
  for trigger in re.findall(r"CREATE\s+TRIGGER\s+(\w+)", sql, re.IGNORECASE):
    assert re.search(rf"DROP\s+TRIGGER\s+IF\s+EXISTS\s+{trigger}\b", sql, re.IGNORECASE), f"{name} : trigger {trigger}"
  # Named constraints live inside a CREATE TABLE IF NOT EXISTS (never replayed on their own).
  assert not re.search(r"ALTER\s+TABLE[^;]*ADD\s+CONSTRAINT", sql, re.IGNORECASE)


def test_the_migrations_follow_the_existing_numbering():
  _sql(MIGRATIONS[0])
  numbers = sorted(int(n.split("_", 1)[0]) for n in os.listdir(INITDB) if re.match(r"\d+_", n))
  assert 78 in numbers and numbers.count(79) == 1 and numbers.count(80) == 1          # consecutive, no duplicate


@pytest.mark.asyncio
async def test_the_schema_is_in_place_when_the_test_database_has_the_migrations():
  from conftest import db_execute
  try:
    present = (await db_execute("SELECT to_regclass('orphee_projects') AS t"))[0]["t"]
  except Exception:
    pytest.skip("Pas de PostgreSQL réel joignable.")
  if not present:
    pytest.skip("Migration 79 non appliquée à la base de test.")
  columns = {(r["table_name"], r["column_name"]) for r in await db_execute(
    "SELECT table_name, column_name FROM information_schema.columns WHERE table_name = ANY(%s)",
    (["orphee_clipper_sources", "orphee_jobs", "orphee_montage_batches", "orphee_montage_renders", "orphee_video_shares"],))}
  for table in ("orphee_clipper_sources", "orphee_jobs", "orphee_montage_batches", "orphee_montage_renders"):
    assert (table, "project_id") in columns
  assert ("orphee_jobs", "pinned_at") in columns and ("orphee_montage_renders", "pinned_at") in columns and ("orphee_clipper_sources", "finished_at") in columns


# ── Rollback: every migration has a script that undoes exactly what it creates ──

def _down(name: str) -> str:
  path = os.path.join(INITDB_DOWN, name.replace(".sql", ".down.sql"))
  if not os.path.isfile(path):
    pytest.skip("Scripts de retour arrière absents de cette image (ils vivent dans athena/initdb_down).")
  with open(path, encoding="utf-8") as f:
    return re.sub(r"--[^\n]*", "", f.read())


@pytest.mark.parametrize("name", MIGRATIONS)
def test_every_migration_has_a_replayable_down_script_that_undoes_what_it_creates(name):
  up, down = _sql(name), _down(name)
  for table in re.findall(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)", up, re.IGNORECASE):
    assert re.search(rf"DROP\s+TABLE\s+IF\s+EXISTS\s+{table}\b", down, re.IGNORECASE), f"{name} : {table} n'est pas supprimée"
  for table, column in re.findall(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+(\w+)", up, re.IGNORECASE):
    assert re.search(rf"ALTER\s+TABLE\s+{table}\s+DROP\s+COLUMN\s+IF\s+EXISTS\s+{column}\b", down, re.IGNORECASE), f"{name} : {table}.{column}"
  for statement in re.findall(r"DROP\s+(?:TABLE|COLUMN|TRIGGER|FUNCTION|CONSTRAINT)\s+(?!IF\s+EXISTS)", down, re.IGNORECASE):
    raise AssertionError(f"{name} : DROP sans IF EXISTS dans le script de retour arrière")
  assert not re.search(r"\b(DELETE\s+FROM|TRUNCATE)\b", down, re.IGNORECASE)


def test_down_scripts_are_not_picked_up_by_the_database_initialisation():
  assert os.path.basename(os.path.normpath(INITDB_DOWN)) == "initdb_down"        # outside initdb/: never run on their own
  if os.path.isdir(INITDB):
    assert not any(name.endswith(".down.sql") for name in os.listdir(INITDB))
