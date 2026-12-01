import pytest

from app import task_cancel, task_queue
from app.routers import video as video_router
from patching import patch_package

pytestmark = pytest.mark.asyncio

USER = {"id": "u1", "is_admin": False}
ADMIN = {"id": "admin1", "is_admin": True}


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture(autouse=True)
def env(monkeypatch):
  monkeypatch.setattr(video_router, "db_get_job", _async_value({"id": "job-1", "user_id": "u1", "title": "x"}))


async def test_active_task_on_queue_is_cancelled_not_deleted(monkeypatch):
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "running"}),
  )
  cancel_calls = []
  monkeypatch.setattr(task_cancel, "cancel", lambda tid: cancel_calls.append(tid) or _async_value(True)())
  delete_calls = []
  monkeypatch.setattr(video_router, "db_delete_job", lambda job_id: delete_calls.append(job_id) or _async_value(None)())

  result = await video_router.delete_job("job-1", USER)

  assert cancel_calls == ["t1"]
  assert delete_calls == []
  assert result == {"detail": "Annulation demandée."}


async def test_queued_task_is_also_cancelled(monkeypatch):
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "queued"}))
  monkeypatch.setattr(task_cancel, "cancel", _async_value(True))

  result = await video_router.delete_job("job-1", USER)

  assert result == {"detail": "Annulation demandée."}


async def test_finished_task_falls_through_to_normal_deletion(monkeypatch):
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "done"}))
  cancel_calls = []
  monkeypatch.setattr(task_cancel, "cancel", lambda tid: cancel_calls.append(tid) or _async_value(True)())
  monkeypatch.setattr(video_router, "db_delete_job", _async_value(None))

  result = await video_router.delete_job("job-1", USER)

  assert cancel_calls == []
  assert result == {"detail": "Job supprimé."}


async def test_no_task_at_all_falls_through_to_normal_deletion(monkeypatch):
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value(None))
  monkeypatch.setattr(video_router, "db_delete_job", _async_value(None))

  result = await video_router.delete_job("job-1", USER)

  assert result == {"detail": "Job supprimé."}


async def test_wrong_owner_is_refused(monkeypatch):
  monkeypatch.setattr(video_router, "db_get_job", _async_value({"id": "job-1", "user_id": "someone-else", "title": "x"}))

  from fastapi import HTTPException
  for stranger in (USER, ADMIN):
    with pytest.raises(HTTPException) as exc_info:
      await video_router.delete_job("job-1", stranger)
    assert exc_info.value.status_code == 404


async def test_admin_cancelling_someone_elses_active_task_sends_an_email(monkeypatch):
  job = {"id": "job-1", "user_id": "someone-else", "title": "x"}
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", _async_value({"id": "t1", "status": "running"}))
  monkeypatch.setattr(task_cancel, "cancel", _async_value(True))
  sent = []
  monkeypatch.setattr(video_router, "send_video_cancelled", lambda *a, **kw: sent.append(a) or _async_value(None)())

  await video_router.cancel_or_delete_job("job-1", job, by_admin=True)   # DELETE /admin/users/{id}/jobs/{job}

  assert len(sent) == 1
