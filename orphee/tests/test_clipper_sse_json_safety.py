import json
import uuid
from datetime import datetime, timezone

import pytest

from app import clipper_store
from app.clipper_views import source_view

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
  real_shaped_step_history = [{
    "id": uuid.uuid4(), "source_id": uuid.uuid4(), "step": "download", "attempt": 1,
    "status": "done", "started_at": datetime.now(timezone.utc), "finished_at": datetime.now(timezone.utc),
    "error_code": None, "message": "ok", "created_at": datetime.now(timezone.utc),
  }]

  view = await source_view(SOURCE, [], is_admin=True, step_history=real_shaped_step_history)

  json.dumps(view)


async def test_source_view_with_a_real_shaped_gemini_run_row_is_json_serializable():
  real_shaped_gemini_runs = [{
    "id": uuid.uuid4(), "source_id": uuid.uuid4(), "chunk_index": 0, "attempt": 1,
    "status": "started", "gemini_model": "gemini-x", "prompt_version": "contents-v4",
    "thinking_level": "MEDIUM", "input_tokens": None, "output_tokens": None, "thinking_tokens": None,
    "created_at": datetime.now(timezone.utc), "finished_at": None, "error": None,
  }]

  view = await source_view(SOURCE, [], is_admin=True, gemini_runs=real_shaped_gemini_runs)

  json.dumps(view)


async def test_db_get_step_history_returns_json_safe_rows(monkeypatch):
  real_row = {
    "id": uuid.uuid4(), "source_id": uuid.uuid4(), "step": "download", "attempt": 1,
    "status": "done", "started_at": datetime.now(timezone.utc), "finished_at": None,
    "error_code": None, "message": None, "created_at": datetime.now(timezone.utc),
  }

  safe = clipper_store._json_safe_row(real_row)

  json.dumps(safe)
  assert isinstance(safe["id"], str)
  assert isinstance(safe["source_id"], str)
  assert isinstance(safe["started_at"], str)
  assert safe["finished_at"] is None
  assert safe["status"] == "done"


async def test_json_safe_row_leaves_non_uuid_non_datetime_fields_untouched():
  row = {"status": "done", "attempt": 1, "score": 3.5, "tags": ["a", "b"], "nested": {"x": 1}}

  safe = clipper_store._json_safe_row(row)

  assert safe == row
  json.dumps(safe)
