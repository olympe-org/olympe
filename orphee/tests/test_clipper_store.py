"""Régressions réelles (observées en test manuel, toutes deux via le flux SSE
qui relit `clipper_store._sources` et fait json.dumps dessus) :

1. update_source(..., field=Jsonb(value)) stockait l'objet Jsonb lui-même en
   mémoire, pas la valeur Python qu'il enrobe -> "Object of type Jsonb is
   not JSON serializable", coupant la connexion en plein milieu de l'analyse.
2. ensure_source_in_memory (utilisé par /retry) recopiait une ligne DB brute
   telle quelle -> ses colonnes TIMESTAMPTZ sont des `datetime` natifs
   psycopg, pas des chaînes -> "Object of type datetime is not JSON
   serializable" à la toute première resynchronisation SSE après un retry
   sur une source tombée hors mémoire (ex. après un redémarrage)."""
import json
from datetime import datetime, timezone

import pytest
from psycopg.types.json import Jsonb

from app import clipper_store

pytestmark = pytest.mark.asyncio


class _FakeConn:
  async def execute(self, *a, **kw):
    pass
  async def commit(self):
    pass
  async def __aenter__(self):
    return self
  async def __aexit__(self, *a):
    return False


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
  async def fake_connect(*a, **kw):
    return _FakeConn()
  monkeypatch.setattr(clipper_store.psycopg.AsyncConnection, "connect", fake_connect)
  clipper_store._sources.clear()
  yield
  clipper_store._sources.clear()


async def test_update_source_unwraps_jsonb_before_storing_in_memory():
  clipper_store._put({"source_id": "s1", "user_id": "u1", "status": "analyzing"})

  await clipper_store.update_source("s1", steps=Jsonb({"download": {"status": "done"}}))

  stored = clipper_store.get_source("s1")
  assert stored["steps"] == {"download": {"status": "done"}}
  json.dumps(stored)  # ne doit jamais lever TypeError sur un objet Jsonb


async def test_update_source_unwraps_jsonb_for_list_values_too():
  clipper_store._put({"source_id": "s1", "user_id": "u1", "status": "analyzing"})

  await clipper_store.update_source("s1", warnings=Jsonb(["Miniatures indisponibles."]))

  stored = clipper_store.get_source("s1")
  assert stored["warnings"] == ["Miniatures indisponibles."]
  json.dumps(stored)


async def test_ensure_source_in_memory_normalizes_datetime_columns(monkeypatch):
  real_created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
  async def fake_db_get_source(source_id):
    return {
      "id": "22222222-2222-2222-2222-222222222222",
      "user_id": "33333333-3333-3333-3333-333333333333",
      "status": "failed", "created_at": real_created_at, "updated_at": real_created_at,
      "steps": {}, "warnings": [],
    }
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)

  source = await clipper_store.ensure_source_in_memory("22222222-2222-2222-2222-222222222222")

  assert source["created_at"] == real_created_at.isoformat()
  assert isinstance(source["created_at"], str)
  json.dumps(source)  # ne doit jamais lever TypeError sur un objet datetime
