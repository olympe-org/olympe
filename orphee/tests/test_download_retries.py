"""A download that fails for a reason that may pass is tried again: shown as waiting (no percentage,
a sentence saying so), one mail only after the last attempt, and never left waiting for ever.
Real queue and worker (claim, execute, fail, reap) on a real database; yt-dlp is replaced."""
import asyncio
import os

import pytest

from app import job_store, task_queue, video_download_task_handler as handler, worker
from app.storage import quota
from app.services import yt_dlp
from app.services import download_pipeline
from app.storage import paths
from conftest import db_execute
from test_download_ready_and_passage import _video
from test_downloads_lot2 import _launch, source  # noqa: F401

PASSING = "yt-dlp a échoué : ERROR: [Instagram] x: Instagram sent an empty media response."


@pytest.fixture
def mails(monkeypatch):
  sent = {"failed": [], "ready": []}

  async def failed(user_id, job_id, title, error, **kwargs):
    sent["failed"].append((job_id, error))

  async def ready(user_id, job_id, *args, **kwargs):
    sent["ready"].append(job_id)

  async def nothing(*args, **kwargs):
    return None

  monkeypatch.setattr(download_pipeline, "send_video_failed", failed)
  monkeypatch.setattr(handler, "send_video_failed", failed)
  monkeypatch.setattr(download_pipeline, "send_video_ready", ready)
  monkeypatch.setattr(download_pipeline, "db_increment_metrics", nothing)
  monkeypatch.setattr(quota, "evict_after_batch", nothing)
  return sent


@pytest.fixture(autouse=True)
async def queue():
  async def clean():
    await db_execute("DELETE FROM orphee_tasks WHERE queue_name = 'video'")
    await db_execute("DELETE FROM orphee_task_resource_slots")
  await clean()
  await task_queue.ensure_resource_slots(task_queue.RESOURCE_DOWNLOAD, 2)
  yield
  await clean()


def _attempts(monkeypatch, *outcomes):
  """One outcome per attempt: an error text, or None for a success. Each reports 70 % first."""
  calls = []

  async def download(job_id, url, folder, on_line=None, **options):
    outcome = outcomes[len(calls)]
    calls.append(job_id)
    for line in ("[download] Destination: a", "[download]  70.0% of 1MiB" if len(calls) == 1 else "[download]  10.0% of 1MiB"):
      on_line(line)
    await asyncio.sleep(0.05)                       # lets the progress be written
    if outcome:
      raise RuntimeError(outcome)
    path = os.path.join(folder, "a.mp4")
    _video(path, [("green", 1)])
    return path, False

  monkeypatch.setattr(yt_dlp, "download", download)
  return calls


async def _work_once(job_id) -> dict:
  """The worker takes the job's task (its waiting time skipped) and runs it to the end."""
  await db_execute("UPDATE orphee_tasks SET run_at = now() WHERE queue_name = 'video' AND status = 'queued'")
  task = await task_queue.claim_next_task("video", worker.WORKER_ID, 60, 5)
  assert task and str(task["related_entity_id"]) == job_id
  await worker._execute_task(task)
  return await _task(job_id)


async def _task(job_id) -> dict:
  (row,) = await db_execute("SELECT * FROM orphee_tasks WHERE related_entity_id = %s", (job_id,))
  return row


def _seen(api, job_id) -> dict:
  return api.get(f"/tracking/download/{job_id}").json()


async def test_a_passing_error_waits_without_a_percentage_then_succeeds_without_any_failure_mail(
    api, source, mails, monkeypatch):
  job_id = _launch(api).json()["job_id"]
  _attempts(monkeypatch, PASSING, None)
  task = await _work_once(job_id)
  assert (task["status"], task["error_kind"], task["attempt"]) == ("queued", "transient", 1)
  assert (await job_store.db_get_job(job_id))["status"] == "pending" and mails["failed"] == []

  sentence = "Petit souci, nouvel essai automatique (2 sur 3)"
  seen = _seen(api, job_id)
  assert (seen["status"], seen["progress"], seen["error"], seen["eta_seconds"]) == ("queued", None, None, None)
  assert seen["message"] == seen["step"] == seen["queue"]["label"] == sentence
  assert seen["data"]["retry"] == {"attempt": 2, "max_attempts": 3}
  (active,) = api.get("/auth/me").json()["active_jobs"]
  assert (active["status"], active["message"]) == ("pending", sentence)
  listed = api.get("/tracking/active").json()["items"]
  assert [i["queue"]["label"] for i in listed if i["id"] == job_id] == [sentence]

  assert (await _work_once(job_id))["status"] == "done"
  done = _seen(api, job_id)
  assert (done["status"], done["progress"]) == ("done", 1.0) and "retry" not in done["data"]
  assert mails == {"failed": [], "ready": [job_id]}


async def test_the_bar_never_goes_back_within_an_attempt_but_a_new_attempt_starts_again(api, source, mails, monkeypatch):
  job_id = _launch(api).json()["job_id"]
  during = []

  async def download(job_id_, url, folder, on_line=None, **options):
    values = ["70.0", "40.0"] if not during else ["10.0"]
    on_line("[download] Destination: a")
    for value in values:
      on_line(f"[download]  {value}% of 1MiB")
    await asyncio.sleep(0.4)
    during.append((await _task(job_id))["progress"]["progress"])
    raise RuntimeError(PASSING)

  monkeypatch.setattr(yt_dlp, "download", download)
  await _work_once(job_id)
  assert _seen(api, job_id)["progress"] is None
  await _work_once(job_id)
  assert during[0] == pytest.approx(0.665, abs=0.01) and during[1] == pytest.approx(0.095, abs=0.01)


async def test_a_new_attempt_is_shown_running_before_its_first_percentage(api, source, mails, monkeypatch):
  job_id = _launch(api).json()["job_id"]
  during = []

  async def download(*args, **kwargs):
    seen = await asyncio.to_thread(_seen, api, job_id)
    during.append((seen["status"], seen["progress"]))
    raise RuntimeError(PASSING)

  monkeypatch.setattr(yt_dlp, "download", download)
  await _work_once(job_id)
  await _work_once(job_id)
  assert during[1] == ("running", None)


async def test_three_passing_errors_end_in_one_failure_and_one_mail(api, source, mails, monkeypatch):
  job_id = _launch(api).json()["job_id"]
  calls = _attempts(monkeypatch, PASSING, PASSING, PASSING)
  statuses = []
  for _ in range(3):
    task = await _work_once(job_id)
    statuses.append((task["status"], (await job_store.db_get_job(job_id))["status"], len(mails["failed"])))
  assert statuses == [("queued", "pending", 0), ("queued", "pending", 0), ("failed", "failed", 1)] and len(calls) == 3
  seen = _seen(api, job_id)
  assert seen["status"] == "failed" and "Réessaie" in seen["error"]["message"] and "retry" not in seen["data"]
  assert not os.path.exists(paths.job_dir(str((await job_store.db_get_job(job_id))["user_id"]), job_id))


@pytest.mark.parametrize("text", ["ERROR: [youtube] x: Private video", "ERROR: [youtube] x: Video unavailable",
                                  "ERROR: Unsupported URL: https://x"])
async def test_what_the_source_says_for_good_is_not_tried_again(api, source, mails, monkeypatch, text):
  job_id = _launch(api).json()["job_id"]
  calls = _attempts(monkeypatch, f"yt-dlp a échoué : {text}")
  task = await _work_once(job_id)
  assert (task["status"], task["error_kind"]) == ("failed", "permanent")
  assert (await job_store.db_get_job(job_id))["status"] == "failed" and len(mails["failed"]) == len(calls) == 1


async def test_cancelling_during_the_wait_stops_the_attempts(api, source, mails, monkeypatch):
  job_id = _launch(api).json()["job_id"]
  calls = _attempts(monkeypatch, PASSING)
  await _work_once(job_id)
  assert api.delete(f"/jobs/{job_id}").json() == {"detail": "Annulation demandée."}
  # waiting for its next attempt, no worker holds it: cancelled at once, nothing left to take
  task = await task_queue.get_latest_task_for_entity("video_job", job_id)
  assert task["status"] == "cancelled"
  assert (await job_store.db_get_job(job_id))["status"] == "cancelled" and len(calls) == 1 and mails["failed"] == []
  assert _seen(api, job_id)["status"] == "cancelled"


async def _worker_disappears(job_id, attempt):
  await db_execute("UPDATE orphee_tasks SET status = 'running', attempt = %s, locked_by = 'mort', "
                   "leased_until = now() - interval '1 minute' WHERE related_entity_id = %s", (attempt, job_id))
  await task_queue.reap_stalled_tasks("test")


async def test_a_worker_lost_with_attempts_left_shows_the_new_attempt(api, source, mails):
  job_id = _launch(api).json()["job_id"]
  await _worker_disappears(job_id, 1)
  assert await handler.close_abandoned_downloads() == 0
  assert _seen(api, job_id)["step"] == "Petit souci, nouvel essai automatique (2 sur 3)"


async def test_a_worker_lost_at_the_last_attempt_closes_the_download_with_one_mail(api, source, mails):
  job_id = _launch(api).json()["job_id"]
  await _worker_disappears(job_id, 3)
  assert (await job_store.db_get_job(job_id))["status"] == "pending"          # the queue alone leaves it so
  closed = await asyncio.gather(handler.close_abandoned_downloads(), handler.close_abandoned_downloads())
  assert sorted(closed) == [0, 1] and mails["failed"] == [(job_id, job_store.INTERRUPTED_MESSAGE)]
  assert _seen(api, job_id)["status"] == "failed" and api.get("/auth/me").json()["active_jobs"] == []


async def test_an_old_leftover_is_closed_without_a_mail_and_a_live_one_is_left_alone(api, source, mails):
  old, waiting = (_launch(api).json()["job_id"] for _ in range(2))
  await db_execute("UPDATE orphee_tasks SET status = 'failed', finished_at = now() - interval '3 days' "
                   "WHERE related_entity_id = %s", (old,))
  assert await handler.close_abandoned_downloads() == 1 and mails["failed"] == []
  assert [(await job_store.db_get_job(j))["status"] for j in (old, waiting)] == ["failed", "pending"]


async def test_a_failure_outside_the_download_itself_does_not_leave_it_waiting(api, source, mails, monkeypatch):
  job_id = _launch(api).json()["job_id"]

  async def broken(*args, **kwargs):
    raise OSError("disque illisible")

  monkeypatch.setattr(handler, "load_policy", broken)
  for _ in range(3):
    task = await _work_once(job_id)
  assert task["status"] == "failed" and await handler.close_abandoned_downloads() == 1
  assert _seen(api, job_id)["status"] == "failed" and len(mails["failed"]) == 1


async def test_a_problem_after_the_success_keeps_the_video(api, source, mails, monkeypatch, db_user):
  job_id = _launch(api).json()["job_id"]
  _attempts(monkeypatch, None)

  async def mail_breaks(*args, **kwargs):
    raise RuntimeError("service de mail injoignable")

  monkeypatch.setattr(download_pipeline, "send_video_ready", mail_breaks)
  assert (await _work_once(job_id))["status"] == "done"
  assert (await job_store.db_get_job(job_id))["status"] == "done" and mails["failed"] == []
  assert os.path.isfile(paths.job_final_path(str(db_user["id"]), job_id))
