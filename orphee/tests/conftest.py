import os

# app.config lève une RuntimeError si ces variables manquent — valeurs factices
# pour pouvoir importer le code applicatif sous pytest, sans vraie DB/API.
os.environ.setdefault("DATABASE_URL", "postgres://test:test@localhost/test")
os.environ.setdefault("JWT_SECRET", "test-secret")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def storage_base(tmp_path, monkeypatch):
  """Aucun test n'écrit jamais sur le vrai volume : tout le stockage (sources,
  rendus, temporaires, anciens jobs) est redirigé sous tmp_path."""
  from app import config
  base = tmp_path / "storage"
  monkeypatch.setattr(config, "STORAGE_BASE", str(base))
  monkeypatch.setattr(config, "STORAGE_ROOT", str(base / "jobs"))
  monkeypatch.setattr(config, "APP_LOG_DIR", str(base / "logs"))
  return base


@pytest.fixture(autouse=True)
def touched(monkeypatch):
  """`touch_source` / `touch_render_download` écrivent en base : jamais pendant
  les tests unitaires. Les appels sont enregistrés (assert touched["sources"])."""
  from app.storage import retention
  calls = {"sources": [], "renders": []}

  async def touch_source(source_id):
    calls["sources"].append(str(source_id))

  async def touch_render_download(render_id):
    calls["renders"].append(str(render_id))

  monkeypatch.setattr(retention, "touch_source", touch_source)
  monkeypatch.setattr(retention, "touch_render_download", touch_render_download)
  return calls


@pytest.fixture(autouse=True)
def reserved(monkeypatch):
  """Les handlers de la file réservent de l'espace disque (base réelle) :
  neutralisé ici, les réservations demandées sont enregistrées
  (reserved == [(kind, octets)]). Voir test_storage_reservations*.py."""
  from contextlib import asynccontextmanager
  from app.storage import reservations
  calls = []

  @asynccontextmanager
  async def reservation(lease, kind, needed):
    calls.append((kind, needed))
    yield

  monkeypatch.setattr(reservations, "reservation", reservation)
  return calls
