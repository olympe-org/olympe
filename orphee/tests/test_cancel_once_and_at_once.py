"""A queued task is cancelled at once; a running one is flagged; one mail per cancellation however
often it is asked. Real database, no worker."""
import asyncio
import os
import uuid

import pytest

from app import clipper_store, job_store, montage_store, task_cancel, task_queue
from app.routers import video as video_router
from app.storage import paths
from conftest import db_execute
from test_cancel_too_late_and_admin_tasks import _analysis, _auth, _download, _render, admin, client  # noqa: F401

KINDS = {"download": ("video_job", "video_download"), "analysis": ("clipper_source", "clipper_analysis"),
         "render": ("montage_render", "montage_render")}


@pytest.fixture
def mails(monkeypatch):
  sent = []

  async def send(*a):
    sent.append(a)
  monkeypatch.setattr(video_router, "send_video_cancelled", send)
  return sent


async def _task(kind, entity_id, user_id, status="queued") -> str:
  entity, task_type = KINDS[kind]
  key = {"download": "job_id", "analysis": "source_id", "render": "render_id"}[kind]
  (row,) = await db_execute(
    "INSERT INTO orphee_tasks (task_type, queue_name, user_id, payload, related_entity_type, related_entity_id, "
    "status, locked_by, leased_until) VALUES (%s, %s, %s, jsonb_build_object(%s::text, %s::text, 'user_id', %s::text), "
    "%s, %s, %s, %s, now() + interval '1 hour') RETURNING id",
    (task_type, f"q-{uuid.uuid4().hex[:8]}", user_id, key, entity_id, user_id, entity, entity_id, status,
     None if status == "queued" else "w1"))
  return str(row["id"])


async def test_a_queued_download_is_cancelled_at_once_with_its_cleaning_and_one_mail(client, db_user, admin, mails):
  user_id, head = str(db_user["id"]), _auth(admin)
  job_id = await _download(user_id)
  task_id = await _task("download", job_id, user_id)
  folder = paths.job_dir(user_id, job_id)
  os.makedirs(folder)
  url = f"/admin/users/{user_id}/jobs/{job_id}"
  assert client.delete(url, headers=head).json() == {"detail": "Annulation demandée."}
  task = await task_queue.get_task(task_id)
  assert task["status"] == "cancelled" and task["finished_at"] is not None
  assert (await job_store.db_get_job(job_id))["status"] == "cancelled" and not os.path.exists(folder)
  assert client.get(f"/admin/users/{user_id}/tasks", headers=head).json()["total"] == 0
  assert client.delete(url, headers=head).json() == {"detail": "Job supprimé."}      # the row, as before
  assert client.delete(url, headers=head).status_code == 404
  assert len(mails) == 1


async def test_a_running_download_asked_five_times_gets_one_mail_and_is_listed_as_cancelling(client, db_user, admin, mails):
  user_id, head = str(db_user["id"]), _auth(admin)
  job_id = await _download(user_id, "downloading")
  task_id = await _task("download", job_id, user_id, "running")
  (item,) = client.get(f"/admin/users/{user_id}/tasks", headers=head).json()["items"]
  assert item["cancel_requested"] is False
  for _ in range(5):
    assert client.delete(f"/admin/users/{user_id}/jobs/{job_id}", headers=head).status_code == 200
  task = await task_queue.get_task(task_id)
  assert task["status"] == "running" and task["cancel_requested"]
  (item,) = client.get(f"/admin/users/{user_id}/tasks", headers=head).json()["items"]
  assert item["cancel_requested"] is True and item["status"] == "running"
  assert len(mails) == 1
  # the worker has ended the task but not yet written the job: still no second mail
  await db_execute("UPDATE orphee_tasks SET status = 'cancelled' WHERE id = %s", (task_id,))
  client.delete(f"/admin/users/{user_id}/jobs/{job_id}", headers=head)
  assert len(mails) == 1


async def test_a_running_download_that_goes_back_to_the_queue_is_not_mailed_twice(db_user, mails):
  user_id = str(db_user["id"])
  job_id = await _download(user_id, "downloading")
  task_id = await _task("download", job_id, user_id, "running")
  job = await job_store.db_get_job(job_id)
  await video_router.cancel_or_delete_job(job_id, job, by_admin=True)
  await db_execute("UPDATE orphee_tasks SET status = 'queued', locked_by = NULL WHERE id = %s", (task_id,))
  await video_router.cancel_or_delete_job(job_id, job, by_admin=True)
  assert (await task_queue.get_task(task_id))["status"] == "cancelled" and len(mails) == 1


async def test_requests_made_at_the_same_time_count_once(db_user):
  user_id = str(db_user["id"])
  for status in ("queued", "running"):
    job_id = await _download(user_id)
    task_id = await _task("download", job_id, user_id, status)
    assert sorted(await asyncio.gather(*(task_cancel.cancel(task_id) for _ in range(5)))) == [False] * 4 + [True]


async def test_a_user_cancelling_first_then_the_admin_sends_nothing(db_user, mails):
  user_id = str(db_user["id"])
  job_id = await _download(user_id, "downloading")
  await _task("download", job_id, user_id, "running")
  job = await job_store.db_get_job(job_id)
  await video_router.cancel_or_delete_job(job_id, job, by_admin=False)
  await video_router.cancel_or_delete_job(job_id, job, by_admin=True)
  assert mails == []


@pytest.mark.parametrize("kind", ["analysis", "render"])
async def test_a_queued_analysis_or_render_is_cancelled_at_once(client, db_user, admin, kind):
  user_id, head = str(db_user["id"]), _auth(admin)
  entity_id = await (_analysis(user_id) if kind == "analysis" else _render(user_id, "queued"))
  task_id = await _task(kind, entity_id, user_id)
  url = f"/admin/users/{user_id}/{'analyses' if kind == 'analysis' else 'renders'}/{entity_id}/cancel"
  assert client.post(url, headers=head).status_code == 200
  read = clipper_store.db_get_source if kind == "analysis" else montage_store.get_render
  assert (await read(entity_id))["status"] == "cancelled"
  assert (await task_queue.get_task(task_id))["status"] == "cancelled"
  assert client.post(url, headers=head).status_code == 409


async def test_no_worker_can_take_a_task_cancelled_in_the_queue(db_user):
  user_id = str(db_user["id"])
  job_id = await _download(user_id)
  task_id = await _task("download", job_id, user_id)
  queue = (await task_queue.get_task(task_id))["queue_name"]
  await task_cancel.cancel(task_id)
  assert await task_queue.claim_next_task(queue, "w2", 30, 10) is None


async def test_a_cleaning_that_fails_is_left_to_a_worker(db_user, monkeypatch):
  user_id = str(db_user["id"])
  job_id = await _download(user_id)
  task_id = await _task("download", job_id, user_id)

  async def broken(task):
    raise RuntimeError("disk")
  monkeypatch.setattr(task_cancel, "_hooks", lambda: {"video_download": broken})
  assert await task_cancel.cancel(task_id) is True
  task = await task_queue.get_task(task_id)
  assert task["status"] == "queued" and task["cancel_requested"] and task["finished_at"] is None
  claimed = await task_queue.claim_next_task(task["queue_name"], "w2", 30, 10)
  assert claimed is not None and claimed["cancel_requested"]            # the worker only cleans such a task
