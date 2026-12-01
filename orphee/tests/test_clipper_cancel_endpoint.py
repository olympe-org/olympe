import pytest
from fastapi import HTTPException

from app import clipper_store, task_queue, task_cancel
from app.routers import clipper as clipper_router
from patching import patch_package

pytestmark = pytest.mark.asyncio

USER = {"id": "u1", "is_admin": False}
ADMIN = {"id": "admin1", "is_admin": True}


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture(autouse=True)
def database(monkeypatch):
  """The route reads the database only: the rows it finds there."""
  rows = {}

  async def read(source_id):
    return rows.get(source_id)

  patch_package(monkeypatch, clipper_store, "db_get_source_json_safe", read)
  return rows


@pytest.fixture
def _seed(database):
  def seed(source_id="s1", **overrides):
    database[source_id] = {"source_id": source_id, "user_id": "u1", "status": clipper_store.ANALYZING, **overrides}
    return database[source_id]
  return seed


async def test_cancel_requests_cancellation_on_the_active_task(monkeypatch, _seed):
  _seed()
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "running"}),
  )
  calls = []
  monkeypatch.setattr(task_cancel, "cancel", lambda task_id: calls.append(task_id) or _async_value(True)())

  result = await clipper_router.cancel_source_analysis("s1", USER)

  assert calls == ["t1"]
  assert result == {"source_id": "s1", "detail": "Annulation demandée."}


async def test_cancel_refuses_an_unknown_source():
  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("missing", USER)

  assert exc_info.value.status_code == 404


async def test_cancel_refuses_a_source_owned_by_someone_else(monkeypatch, _seed):
  _seed(user_id="someone-else")

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", USER)

  assert exc_info.value.status_code == 404


async def test_an_admin_cannot_cancel_someone_elses_source_through_the_user_route(monkeypatch, _seed):
  _seed(user_id="someone-else")

  async def forbidden(*a, **kw):
    raise AssertionError("rien ne doit être annulé")
  monkeypatch.setattr(task_cancel, "cancel", forbidden)

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", ADMIN)

  assert exc_info.value.status_code == 404


async def test_cancel_refuses_a_source_that_is_not_active(_seed):
  _seed(status=clipper_store.ANALYZED)

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", USER)

  assert exc_info.value.status_code == 409


async def test_cancel_refuses_when_no_task_is_actually_in_flight(monkeypatch, _seed):
  _seed()
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value(None))

  with pytest.raises(HTTPException) as exc_info:
    await clipper_router.cancel_source_analysis("s1", USER)

  assert exc_info.value.status_code == 409


async def test_cancel_refuses_when_the_task_already_finished(monkeypatch, _seed):
  _seed()
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "done"}))

  with pytest.raises(HTTPException):
    await clipper_router.cancel_source_analysis("s1", USER)
