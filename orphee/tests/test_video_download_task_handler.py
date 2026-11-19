"""video_download_task_handler.py — téléchargement simple sur la file
(brief, tâche 6, 2026-11-18). Tout mocké (job_store/task_queue/pipeline) —
jamais de vrai appel yt-dlp/réseau ici."""
import pytest

from app import job_store, task_queue, video_download_task_handler as handler

pytestmark = pytest.mark.asyncio


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


def _lease() -> task_queue.TaskLease:
  return task_queue.TaskLease(task_id="task-1", worker_id="worker-a", lease_token=1)


def _task(job_id: str = "job-1") -> dict:
  return {
    "id": "task-1",
    "payload": {
      "job_id": job_id, "user_id": "u1", "max_jobs": 3,
      "url": "https://x", "start_time": None, "duration": None, "source_duration": 600,
    },
  }


@pytest.fixture(autouse=True)
def env(monkeypatch):
  monkeypatch.setattr(task_queue, "circuit_breaker_may_proceed", _async_value(True))
  acquired = {"value": True}
  released = []

  async def fake_acquire(resource, lease):
    return acquired["value"]

  async def fake_release(resource, lease):
    released.append((resource, lease))

  monkeypatch.setattr(task_queue, "acquire_resource_slot", fake_acquire)
  monkeypatch.setattr(task_queue, "release_resource_slot", fake_release)

  monkeypatch.setattr(handler, "_run_download_pipeline", _async_value(None))
  monkeypatch.setattr(
    job_store, "db_get_job", _async_value({"id": "job-1", "status": job_store.DONE, "error": None}),
  )
  # video_download_task_handler.py importe record_pi_download_outcome via
  # `from .services.pi_circuit_breaker import ...` — ce nom est copié dans
  # SON espace de noms à l'import ; patcher pi_circuit_breaker lui-même
  # n'aurait aucun effet sur l'appel réel (il faut patcher `handler.` ici).
  pi_calls = []
  monkeypatch.setattr(
    handler, "record_pi_download_outcome",
    lambda apply_proxy, ok, error_message=None: pi_calls.append((apply_proxy, ok, error_message)) or _async_value(None)(),
  )

  return {"acquired": acquired, "released": released, "pi_calls": pi_calls}


async def test_successful_download_releases_the_slot_and_records_success(env):
  lease = _lease()
  await handler.handle_video_download(_task(), lease)

  assert env["released"] == [(task_queue.RESOURCE_DOWNLOAD, lease)]
  assert env["pi_calls"] == [(True, True, None)]


async def test_circuit_breaker_open_requeues_without_acquiring_any_slot(monkeypatch, env):
  monkeypatch.setattr(task_queue, "circuit_breaker_may_proceed", _async_value(False))
  acquire_calls = []
  monkeypatch.setattr(task_queue, "acquire_resource_slot", lambda *a: acquire_calls.append(1))

  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await handler.handle_video_download(_task(), _lease())

  assert acquire_calls == []  # jamais même tenté : refusé avant le créneau


async def test_no_download_slot_free_requeues_without_running_the_pipeline(monkeypatch, env):
  env["acquired"]["value"] = False
  pipeline_calls = []
  monkeypatch.setattr(handler, "_run_download_pipeline", lambda *a: pipeline_calls.append(1))

  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await handler.handle_video_download(_task(), _lease())

  assert pipeline_calls == []
  assert env["released"] == []  # jamais acquis -> rien à relâcher


async def test_failed_download_raises_task_business_failure_and_records_failure(monkeypatch, env):
  monkeypatch.setattr(
    job_store, "db_get_job",
    _async_value({"id": "job-1", "status": job_store.FAILED, "error": "HTTP Error 403: Forbidden"}),
  )
  lease = _lease()

  with pytest.raises(task_queue.TaskBusinessFailure) as exc_info:
    await handler.handle_video_download(_task(), lease)

  assert str(exc_info.value) == "HTTP Error 403: Forbidden"
  assert exc_info.value.error_kind == task_queue.TRANSIENT
  assert env["pi_calls"] == [(True, False, "HTTP Error 403: Forbidden")]
  # Le créneau doit être relâché même sur un échec métier (même esprit que
  # RESOURCE_ANALYSIS, brief suite tâche 2) — jamais laissé tenu.
  assert env["released"] == [(task_queue.RESOURCE_DOWNLOAD, lease)]


# ── Progression en direct (brief, suite tâche 6, 2026-11-18) ───────────────

async def test_handle_video_download_sets_and_clears_the_progress_reporter(monkeypatch, env):
  seen = []
  monkeypatch.setattr(job_store, "set_progress_reporter", lambda r: seen.append(r))

  await handler.handle_video_download(_task(), _lease())

  assert len(seen) == 2
  assert isinstance(seen[0], task_queue.ProgressReporter)  # posé avant le pipeline
  assert seen[1] is None  # puis retiré, même en cas de succès


async def test_handle_video_download_clears_the_progress_reporter_even_on_failure(monkeypatch, env):
  monkeypatch.setattr(
    job_store, "db_get_job", _async_value({"id": "job-1", "status": job_store.FAILED, "error": "boom"}),
  )
  seen = []
  monkeypatch.setattr(job_store, "set_progress_reporter", lambda r: seen.append(r))

  with pytest.raises(task_queue.TaskBusinessFailure):
    await handler.handle_video_download(_task(), _lease())

  assert seen[-1] is None


# ── Annulation réelle : nettoyage des fichiers partiels (brief, suite tâche
# 6, 2026-11-18) ─────────────────────────────────────────────────────────────

def _cancel_task(job_id: str = "job-1", user_id: str = "u1") -> dict:
  return {"id": "task-1", "payload": {"job_id": job_id, "user_id": user_id}}


async def test_cancel_hook_marks_job_cancelled_and_removes_the_job_dir(monkeypatch, tmp_path):
  monkeypatch.setattr(handler, "STORAGE_ROOT", str(tmp_path))
  job_dir = tmp_path / "u1" / "job-1"
  job_dir.mkdir(parents=True)
  (job_dir / "raw.mp4").write_bytes(b"partial")

  calls = []
  monkeypatch.setattr(job_store, "db_update_job_status", lambda job_id, status: calls.append((job_id, status)) or _async_value(None)())

  await handler.handle_video_download_cancelled(_cancel_task())

  assert calls == [("job-1", job_store.CANCELLED)]
  assert not job_dir.exists()


async def test_cancel_hook_does_not_fail_when_the_job_dir_is_already_gone(monkeypatch, tmp_path):
  monkeypatch.setattr(handler, "STORAGE_ROOT", str(tmp_path))
  monkeypatch.setattr(job_store, "db_update_job_status", _async_value(None))

  await handler.handle_video_download_cancelled(_cancel_task())  # ne doit pas lever


async def test_cancel_hook_is_registered_for_the_video_download_task_type():
  assert handler.TASK_CANCEL_HOOKS[handler.TASK_TYPE] is handler.handle_video_download_cancelled
