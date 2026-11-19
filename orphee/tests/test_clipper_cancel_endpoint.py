"""routers/clipper.py:cancel_source_analysis — équivalent de DELETE
/jobs/{id} pour le clipper (brief, suite tâche 6, 2026-11-18). Appelle la
fonction de route directement (comme le reste du projet ne teste pas les
routeurs via TestClient) — tout mocké, jamais de vraie DB ici."""
import pytest
from fastapi import HTTPException

from app import clipper_store, task_queue
from app.routers import clipper as clipper_router

pytestmark = pytest.mark.asyncio

USER = {"id": "u1", "is_admin": False}
ADMIN = {"id": "admin1", "is_admin": True}


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture(autouse=True)
def clear_sources():
  clipper_store._sources.clear()
  yield
  clipper_store._sources.clear()


def _seed(source_id="s1", **overrides):
  base = {"source_id": source_id, "user_id": "u1", "status": clipper_store.ANALYZING}
  base.update(overrides)
  clipper_store._put(base)
  return base


async def test_cancel_requests_cancellation_on_the_active_task(monkeypatch):
  _seed()
  monkeypatch.setattr(
    task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "running"}),
  )
  calls = []
  monkeypatch.setattr(task_queue, "cancel_task", lambda task_id: calls.append(task_id) or _async_value(True)())

  result = await clipper_router.cancel_source_analysis("s1", USER)

  assert calls == ["t1"]
  assert result == {"source_id": "s1", "detail": "Annulation demandée."}


async def test_cancel_refuses_an_unknown_source(monkeypatch):
  monkeypatch.setattr(clipper_store, "db_get_source", _async_value(None))

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("missing", USER)

  assert exc_info.value.status_code == 404


async def test_cancel_refuses_a_source_owned_by_someone_else(monkeypatch):
  _seed(user_id="someone-else")

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", USER)

  assert exc_info.value.status_code == 404  # jamais 403 : ne révèle pas que la source existe


async def test_admin_can_cancel_any_users_source(monkeypatch):
  _seed(user_id="someone-else")
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "queued"}))
  monkeypatch.setattr(task_queue, "cancel_task", _async_value(True))

  result = await clipper_router.cancel_source_analysis("s1", ADMIN)

  assert result["detail"] == "Annulation demandée."


async def test_cancel_refuses_a_source_that_is_not_active():
  _seed(status=clipper_store.ANALYZED)

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", USER)

  assert exc_info.value.status_code == 409


async def test_cancel_refuses_when_no_task_is_actually_in_flight(monkeypatch):
  _seed()
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async_value(None))

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", USER)

  assert exc_info.value.status_code == 409


async def test_cancel_refuses_when_the_task_already_finished(monkeypatch):
  _seed()
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "done"}))

  with pytest.raises(HTTPException):
    await clipper_router.cancel_source_analysis("s1", USER)
