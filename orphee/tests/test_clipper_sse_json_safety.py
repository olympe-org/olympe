"""Bug réel corrigé, 2026-11-19 : un run manuel réel (clipper_test.py contre
l'API en marche) a coupé le flux SSE en plein milieu avec
`TypeError: Object of type UUID is not JSON serializable`. Cause : `_sse_event`
sérialise avec un `json.dumps` NU (pas l'encodeur de FastAPI, qui convertit
UUID/datetime automatiquement pour les routes JSON normales) — tout champ
UUID/datetime brut dans ce que `_source_view` construit fait planter le
flux. `step_history`/`gemini_runs` venaient directement de la base SANS
conversion (`dict(r) for r in rows`) — jamais remarqué avant car tous les
tests existants de _source_view utilisaient des dicts déjà "propres"
(timestamps déjà en chaînes) au lieu de vrais uuid.UUID/datetime, qui ne
ressemblent à rien de ce qu'une vraie ligne Postgres renvoie réellement."""
import json
import uuid
from datetime import datetime, timezone

import pytest

from app import clipper_store
from app.routers.clipper import _source_view

pytestmark = pytest.mark.asyncio


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


SOURCE = {
  "source_id": "s1", "status": "analyzing", "title": "x", "platform": "youtube",
  "message": None, "error": None, "error_code": None,
  "created_at": "2026-11-19T00:00:00Z", "updated_at": "2026-11-19T00:00:00Z",
  "requested_start_seconds": 0.0, "requested_end_seconds": 60.0,
}


@pytest.fixture(autouse=True)
def no_real_prices(monkeypatch):
  from app.services import pricing
  monkeypatch.setattr(pricing.admin_settings, "get_effective", _async_value(0.0))


async def test_source_view_with_a_real_shaped_step_history_row_is_json_serializable():
  """Reproduit EXACTEMENT la forme d'une vraie ligne orphee_clipper_step_history
  (id/source_id en uuid.UUID, started_at/finished_at en datetime) — avant
  le correctif, json.dumps levait TypeError dessus."""
  real_shaped_step_history = [{
    "id": uuid.uuid4(), "source_id": uuid.uuid4(), "step": "download", "attempt": 1,
    "status": "done", "started_at": datetime.now(timezone.utc), "finished_at": datetime.now(timezone.utc),
    "error_code": None, "message": "ok", "created_at": datetime.now(timezone.utc),
  }]

  view = await _source_view(SOURCE, [], is_admin=True, step_history=real_shaped_step_history)

  json.dumps(view)  # ne doit jamais lever


async def test_source_view_with_a_real_shaped_gemini_run_row_is_json_serializable():
  real_shaped_gemini_runs = [{
    "id": uuid.uuid4(), "source_id": uuid.uuid4(), "chunk_index": 0, "attempt": 1,
    "status": "started", "gemini_model": "gemini-x", "prompt_version": "contents-v4",
    "thinking_level": "MEDIUM", "input_tokens": None, "output_tokens": None, "thinking_tokens": None,
    "created_at": datetime.now(timezone.utc), "finished_at": None, "error": None,
  }]

  view = await _source_view(SOURCE, [], is_admin=True, gemini_runs=real_shaped_gemini_runs)

  json.dumps(view)  # ne doit jamais lever


async def test_db_get_step_history_returns_json_safe_rows(monkeypatch):
  """clipper_store._json_safe_row appliqué à la source — vérifié directement
  sans vraie DB (la vraie DB est déjà couverte par test_clipper_step_history.py,
  qui ne vérifiait que les champs scalaires avant ce correctif)."""
  real_row = {
    "id": uuid.uuid4(), "source_id": uuid.uuid4(), "step": "download", "attempt": 1,
    "status": "done", "started_at": datetime.now(timezone.utc), "finished_at": None,
    "error_code": None, "message": None, "created_at": datetime.now(timezone.utc),
  }

  safe = clipper_store._json_safe_row(real_row)

  json.dumps(safe)  # ne doit jamais lever
  assert isinstance(safe["id"], str)
  assert isinstance(safe["source_id"], str)
  assert isinstance(safe["started_at"], str)
  assert safe["finished_at"] is None  # jamais transformé en "None" ni en erreur
  assert safe["status"] == "done"  # les champs non UUID/datetime restent inchangés


async def test_json_safe_row_leaves_non_uuid_non_datetime_fields_untouched():
  row = {"status": "done", "attempt": 1, "score": 3.5, "tags": ["a", "b"], "nested": {"x": 1}}

  safe = clipper_store._json_safe_row(row)

  assert safe == row
  json.dumps(safe)
