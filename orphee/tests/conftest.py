import os

# app.config raises a RuntimeError when these variables are missing: dummy values let the application
# code be imported under pytest, without a real DB or API.
os.environ.setdefault("DATABASE_URL", "postgres://test:test@localhost/test")
os.environ.setdefault("JWT_SECRET", "test-secret")

import pytest  # noqa: E402
from patching import patch_package


@pytest.fixture(autouse=True)
def storage_base(tmp_path, monkeypatch):
  """No test ever writes to the real volume: all storage (sources, renders, temp files, old jobs) is redirected under tmp_path."""
  from app import config
  base = tmp_path / "storage"
  monkeypatch.setattr(config, "STORAGE_BASE", str(base))
  monkeypatch.setattr(config, "STORAGE_ROOT", str(base / "jobs"))
  monkeypatch.setattr(config, "APP_LOG_DIR", str(base / "logs"))
  return base


@pytest.fixture(autouse=True)
def touched(monkeypatch):
  """`touch_source` / `touch_render_download` write to the database: never during unit tests.
  The calls are recorded instead (assert touched["sources"])."""
  from app.storage import retention
  calls = {"sources": [], "renders": []}

  async def touch_source(source_id):
    calls["sources"].append(str(source_id))

  async def touch_render_download(render_id):
    calls["renders"].append(str(render_id))

  patch_package(monkeypatch, retention, "touch_source", touch_source)
  patch_package(monkeypatch, retention, "touch_render_download", touch_render_download)
  return calls


@pytest.fixture(autouse=True)
def reserved(monkeypatch):
  """Queue handlers reserve disk space (real database): disabled here, the requested reservations are
  recorded instead (reserved == [(kind, bytes)]). See test_storage_reservations*.py."""
  from contextlib import asynccontextmanager
  from app.storage import reservations
  calls = []

  @asynccontextmanager
  async def reservation(lease, kind, needed):
    calls.append((kind, needed))
    yield

  monkeypatch.setattr(reservations, "reservation", reservation)
  return calls


@pytest.fixture(autouse=True)
def download_activation(monkeypatch):
  """The download retention rule dates its own arrival in the database the first time the policy is
  read. Tests start with it long in place (no transition), and nothing is written. The transition
  has its own tests (test_download_ttl.py), which set it explicitly."""
  from app.storage import settings

  async def record(previous_ttl_days):
    return {"since": "2000-01-01T00:00:00+00:00", "previous_ttl_days": previous_ttl_days}

  real = settings.record_activation
  monkeypatch.setattr(settings, "record_activation", record)
  return real


@pytest.fixture
def no_regeneration_guard(monkeypatch):
  """For the tests of the regeneration routes on a fake store: the guard reads the families in the
  real database. It is tested on one in test_regeneration_family.py."""
  from contextlib import asynccontextmanager
  from app.videos import regeneration

  @asynccontextmanager
  async def exclusive(kind, video_id, user_id):
    yield

  async def family(kind, video_id, user_id):
    return []

  monkeypatch.setattr(regeneration, "exclusive", exclusive)
  monkeypatch.setattr(regeneration, "family", family)


# ── Real PostgreSQL (projects, videos, sharing) ──────────────────────────────
# Same principle as test_storage_retention_db.py: each test creates ITS OWN rows (the user is deleted at
# the end and deletions cascade) and never touches the others. Tests skip cleanly when the database or
# the migrations are missing (applied by hand: 79 and 80, plus 84 for projects; 81, 82 and 83 have their own tests).

async def db_execute(query, params=()):
  import psycopg
  from psycopg.rows import dict_row
  from app.config import DATABASE_URL
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cursor = await conn.execute(query, params)
    rows = [dict(r) for r in await cursor.fetchall()] if cursor.description else []
    await conn.commit()
  return rows


@pytest.fixture
async def db_user():
  """A real user (a dict like `require_auth`'s), deleted at the end of the test."""
  import uuid
  try:
    for table in ("orphee_projects", "orphee_video_shares"):
      if not (await db_execute("SELECT to_regclass(%s) AS t", (table,)))[0]["t"]:
        pytest.skip(f"Migration manquante ({table}) : applique athena/initdb/79_ et 80_ à la base de test.")
    if not await db_execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'orphee_projects' AND column_name = 'furthest_step'"):
      pytest.skip("Migration manquante (orphee_projects.furthest_step) : applique athena/initdb/84_ à la base de test.")
  except pytest.skip.Exception:
    raise
  except Exception:
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL.")
  user_id = str(uuid.uuid4())
  row = (await db_execute(
    "INSERT INTO orphee_users (id, username, password_hash, email, features) VALUES (%s, %s, 'x', %s, %s) RETURNING *",
    (user_id, f"project-test-{uuid.uuid4().hex[:10]}", "project-test@example.invalid", ["clipper"]),
  ))[0]
  yield row
  await db_execute("DELETE FROM orphee_users WHERE id = %s", (user_id,))      # cascades: projects, videos, links, tasks


@pytest.fixture
def api(db_user):
  """A TestClient signed in as `db_user` (the authentication dependency is overridden)."""
  from fastapi.testclient import TestClient
  from app.auth import require_auth
  from app.main import app

  app.dependency_overrides[require_auth] = lambda: db_user
  yield TestClient(app)
  app.dependency_overrides.clear()
