import pytest

from app import clipper_task_handler, clipper_store, task_queue
from patching import patch_package

pytestmark = pytest.mark.asyncio


def _task(payload: dict, forced_steps_done: list[str] | None = None, attempt: int = 1, max_attempts: int = 3) -> dict:
  return {
    "id": "task-1", "payload": payload, "forced_steps_done": forced_steps_done or [],
    "attempt": attempt, "max_attempts": max_attempts,
  }


def _lease() -> task_queue.TaskLease:
  return task_queue.TaskLease(task_id="task-1", worker_id="worker-a", lease_token=1)


@pytest.fixture(autouse=True)
def fake_run_analysis(monkeypatch):
  calls = []

  async def fake(**kwargs):
    calls.append(kwargs)

  monkeypatch.setattr(clipper_task_handler, "run_analysis", fake)
  return calls


@pytest.fixture(autouse=True)
def fake_resume(monkeypatch):
  async def fake(source_id):
    return {"source_id": source_id, "status": "failed", "steps": {}}

  patch_package(monkeypatch, clipper_store, "ensure_source_in_memory", fake)


@pytest.fixture(autouse=True)
def fake_db_get_source(monkeypatch):
  async def fake(source_id):
    return {"id": source_id, "status": clipper_store.ANALYZED, "error": None, "error_code": None}

  patch_package(monkeypatch, clipper_store, "db_get_source", fake)


@pytest.fixture(autouse=True)
def fake_resource_slot(monkeypatch):
  released = []

  async def fake_acquire(resource, lease):
    return True

  async def fake_release(resource, lease):
    released.append((resource, lease))

  patch_package(monkeypatch, task_queue, "acquire_resource_slot", fake_acquire)
  patch_package(monkeypatch, task_queue, "release_resource_slot", fake_release)
  return released


async def test_already_forced_step_is_removed_from_only_steps(fake_run_analysis):
  task = _task(
    {"source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
     "requested_start": 0.0, "requested_end": 10.0, "only_steps": ["gemini", "verify"]},
    forced_steps_done=["gemini"],
  )

  await clipper_task_handler.handle_clipper_analysis(task, _lease())

  assert fake_run_analysis[0]["only_steps"] == {"verify"}


async def test_only_steps_none_stays_none_not_empty_set(fake_run_analysis):
  task = _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })

  await clipper_task_handler.handle_clipper_analysis(task, _lease())

  assert fake_run_analysis[0]["only_steps"] is None


async def test_all_requested_steps_already_forced_yields_empty_set_not_none(fake_run_analysis):
  task = _task(
    {"source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
     "requested_start": 0.0, "requested_end": 10.0, "only_steps": ["gemini"]},
    forced_steps_done=["gemini"],
  )

  await clipper_task_handler.handle_clipper_analysis(task, _lease())

  assert fake_run_analysis[0]["only_steps"] == set()


async def test_resume_comes_from_live_db_read_not_from_payload(monkeypatch, fake_run_analysis):
  seen = {}

  async def fake_ensure(source_id):
    seen["source_id"] = source_id
    return {"source_id": source_id, "status": "analyzing", "steps": {"download": {"status": "done"}}}

  patch_package(monkeypatch, clipper_store, "ensure_source_in_memory", fake_ensure)
  task = _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })

  await clipper_task_handler.handle_clipper_analysis(task, _lease())

  assert seen["source_id"] == "s1"
  assert fake_run_analysis[0]["resume"]["steps"] == {"download": {"status": "done"}}


async def test_lease_is_forwarded_to_run_analysis(fake_run_analysis):
  task = _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })
  lease = task_queue.TaskLease("task-42", "worker-a", 3)

  await clipper_task_handler.handle_clipper_analysis(task, lease)

  assert fake_run_analysis[0]["lease"] == lease


def _task_for_business_failure():
  return _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })


async def test_business_failure_after_run_analysis_raises_task_business_failure(monkeypatch, fake_run_analysis):
  async def fake_db_get_source(source_id):
    return {"id": source_id, "status": clipper_store.FAILED, "error": "boom", "error_code": "SOURCE_FILE_CORRUPT"}
  patch_package(monkeypatch, clipper_store, "db_get_source", fake_db_get_source)

  with pytest.raises(task_queue.TaskBusinessFailure) as exc_info:
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())
  assert str(exc_info.value) == "boom"
  assert exc_info.value.error_kind == "transient"  # SOURCE_FILE_CORRUPT: a retry may work


async def test_business_failure_with_permanent_code_is_classified_permanent(monkeypatch, fake_run_analysis):
  async def fake_db_get_source(source_id):
    return {"id": source_id, "status": clipper_store.FAILED, "error": "vidéo privée", "error_code": "SOURCE_PRIVATE"}
  patch_package(monkeypatch, clipper_store, "db_get_source", fake_db_get_source)

  with pytest.raises(task_queue.TaskBusinessFailure) as exc_info:
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())
  assert exc_info.value.error_kind == "permanent"


async def test_successful_analysis_does_not_raise(fake_run_analysis):
  await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())


async def test_analysis_slot_is_released_after_a_successful_run(fake_run_analysis, fake_resource_slot):
  lease = _lease()
  await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), lease)

  assert fake_resource_slot == [(task_queue.RESOURCE_ANALYSIS, lease)]


async def test_analysis_slot_is_released_even_on_business_failure(monkeypatch, fake_run_analysis, fake_resource_slot):
  async def fake_db_get_source(source_id):
    return {"id": source_id, "status": clipper_store.FAILED, "error": "boom", "error_code": "SOURCE_FILE_CORRUPT"}
  patch_package(monkeypatch, clipper_store, "db_get_source", fake_db_get_source)
  lease = _lease()

  with pytest.raises(task_queue.TaskBusinessFailure):
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), lease)

  assert fake_resource_slot == [(task_queue.RESOURCE_ANALYSIS, lease)]


async def test_no_slot_available_requeues_without_consuming_an_attempt_and_never_runs(monkeypatch, fake_run_analysis):
  async def fake_acquire_none_free(resource, lease):
    return False
  patch_package(monkeypatch, task_queue, "acquire_resource_slot", fake_acquire_none_free)
  released = []
  patch_package(monkeypatch, task_queue, "release_resource_slot", lambda r, l: released.append(1))

  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())

  assert fake_run_analysis == []
  assert released == []


def _extract_task(moment_id: str = "m1") -> dict:
  return {"id": "task-2", "payload": {"moment_id": moment_id}}


async def test_handle_transcribe_extract_calls_transcribe_extract_with_the_lease(monkeypatch):
  calls = []
  async def fake_transcribe_extract(moment_id, lease=None):
    calls.append((moment_id, lease))
  monkeypatch.setattr(clipper_task_handler, "transcribe_extract", fake_transcribe_extract)

  lease = _lease()
  await clipper_task_handler.handle_clipper_transcribe_extract(_extract_task("m1"), lease)

  assert calls == [("m1", lease)]


async def test_handle_transcribe_extract_translates_clipper_error_into_task_business_failure(monkeypatch):
  from app.services.clipper_errors import ClipperError

  async def fake_transcribe_extract(moment_id, lease=None):
    raise ClipperError("SOURCE_FILE_CORRUPT", "Fichier corrompu.")
  monkeypatch.setattr(clipper_task_handler, "transcribe_extract", fake_transcribe_extract)

  with pytest.raises(task_queue.TaskBusinessFailure) as exc_info:
    await clipper_task_handler.handle_clipper_transcribe_extract(_extract_task(), _lease())

  assert str(exc_info.value) == "Fichier corrompu."
  assert exc_info.value.error_kind == "transient"  # SOURCE_FILE_CORRUPT


async def test_handle_transcribe_extract_success_does_not_raise(monkeypatch):
  async def fake_transcribe_extract(moment_id, lease=None):
    return {"status": "done"}
  monkeypatch.setattr(clipper_task_handler, "transcribe_extract", fake_transcribe_extract)

  await clipper_task_handler.handle_clipper_transcribe_extract(_extract_task(), _lease())


async def test_cancel_hook_marks_the_source_cancelled_without_touching_files(monkeypatch):
  calls = []
  async def fake_update_source(source_id, **kwargs):
    calls.append((source_id, kwargs))
  patch_package(monkeypatch, clipper_store, "update_source", fake_update_source)

  async def not_debited(source_id):
    return {"status": clipper_store.ANALYZING, "credit_consumed_at": None}
  patch_package(monkeypatch, clipper_store, "db_get_source", not_debited)

  await clipper_task_handler.handle_clipper_analysis_cancelled(_task_for_business_failure())

  assert calls == [("s1", {"status": clipper_store.CANCELLED, "message": "Analyse annulée."})]


async def test_cancel_hook_is_registered_for_the_clipper_analysis_task_type():
  assert clipper_task_handler.TASK_CANCEL_HOOKS[clipper_task_handler.TASK_TYPE] is (
    clipper_task_handler.handle_clipper_analysis_cancelled
  )
