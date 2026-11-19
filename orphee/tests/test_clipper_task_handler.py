"""handle_clipper_analysis ne doit jamais refaire tourner une étape forcée
une deuxième fois (brief phase A, point 2), et doit toujours relire l'état
courant de la source en base plutôt que faire confiance au payload figé à
l'enqueue (brief phase A, points 2 et 8)."""
import pytest

from app import clipper_task_handler, clipper_store, task_queue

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

  monkeypatch.setattr(clipper_store, "ensure_source_in_memory", fake)


@pytest.fixture(autouse=True)
def fake_db_get_source(monkeypatch):
  """Défaut : l'analyse a réussi (brief phase A, résistance) — les tests
  dédiés à l'échec métier (plus bas) écrasent ce mock localement."""
  async def fake(source_id):
    return {"id": source_id, "status": clipper_store.ANALYZED, "error": None, "error_code": None}

  monkeypatch.setattr(clipper_store, "db_get_source", fake)


@pytest.fixture(autouse=True)
def fake_resource_slot(monkeypatch):
  """Défaut : un créneau "analysis" est toujours libre (brief, suite tâche
  2, 2026-11-18) — le test dédié à la contention (plus bas) écrase
  acquire_resource_slot localement pour simuler un créneau plein."""
  released = []

  async def fake_acquire(resource, lease):
    return True

  async def fake_release(resource, lease):
    released.append((resource, lease))

  monkeypatch.setattr(task_queue, "acquire_resource_slot", fake_acquire)
  monkeypatch.setattr(task_queue, "release_resource_slot", fake_release)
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
  """set() est volontairement distinct de None ici : _steps_to_run traite un
  set() vide comme "pas de only_steps" (reprise normale) via `if only_steps:`
  — c'est exactement le comportement voulu une fois l'étape forcée déjà
  rejouée par une tentative précédente de cette même tâche."""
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

  monkeypatch.setattr(clipper_store, "ensure_source_in_memory", fake_ensure)
  task = _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })

  await clipper_task_handler.handle_clipper_analysis(task, _lease())

  assert seen["source_id"] == "s1"
  assert fake_run_analysis[0]["resume"]["steps"] == {"download": {"status": "done"}}


async def test_lease_is_forwarded_to_run_analysis(fake_run_analysis):
  """run_analysis a besoin du bail complet (task_id/worker_id/lease_token),
  pas seulement de task_id — la persistance par tranche Gemini le fence
  dessus (brief phase A, résistance, suite, 2026-11-18)."""
  task = _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })
  lease = task_queue.TaskLease("task-42", "worker-a", 3)

  await clipper_task_handler.handle_clipper_analysis(task, lease)

  assert fake_run_analysis[0]["lease"] == lease


# ── Échec métier remonté au niveau tâche (brief phase A, résistance,
# 2026-11-18 — "sinon la supervision ment") ─────────────────────────────────

def _task_for_business_failure():
  return _task({
    "source_id": "s1", "user_id": "u1", "url": "https://x", "platform": "youtube",
    "requested_start": 0.0, "requested_end": 10.0, "only_steps": None,
  })


async def test_business_failure_after_run_analysis_raises_task_business_failure(monkeypatch, fake_run_analysis):
  async def fake_db_get_source(source_id):
    return {"id": source_id, "status": clipper_store.FAILED, "error": "boom", "error_code": "SOURCE_FILE_CORRUPT"}
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)

  with pytest.raises(task_queue.TaskBusinessFailure) as exc_info:
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())
  assert str(exc_info.value) == "boom"
  assert exc_info.value.error_kind == "transient"  # SOURCE_FILE_CORRUPT : nouvelle tentative plausible


async def test_business_failure_with_permanent_code_is_classified_permanent(monkeypatch, fake_run_analysis):
  async def fake_db_get_source(source_id):
    return {"id": source_id, "status": clipper_store.FAILED, "error": "vidéo privée", "error_code": "SOURCE_PRIVATE"}
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)

  with pytest.raises(task_queue.TaskBusinessFailure) as exc_info:
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())
  assert exc_info.value.error_kind == "permanent"


async def test_successful_analysis_does_not_raise(fake_run_analysis):
  """Contre-épreuve : le chemin heureux (status=analyzed, mock par défaut
  de fake_db_get_source) ne doit jamais lever — sinon toute analyse réussie
  serait aussi marquée en échec côté file."""
  await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())  # ne doit pas lever


# ── Limite globale de concurrence sur les analyses (brief, suite tâche 2,
# 2026-11-18) ────────────────────────────────────────────────────────────────

async def test_analysis_slot_is_released_after_a_successful_run(fake_run_analysis, fake_resource_slot):
  lease = _lease()
  await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), lease)

  assert fake_resource_slot == [(task_queue.RESOURCE_ANALYSIS, lease)]


async def test_analysis_slot_is_released_even_on_business_failure(monkeypatch, fake_run_analysis, fake_resource_slot):
  async def fake_db_get_source(source_id):
    return {"id": source_id, "status": clipper_store.FAILED, "error": "boom", "error_code": "SOURCE_FILE_CORRUPT"}
  monkeypatch.setattr(clipper_store, "db_get_source", fake_db_get_source)
  lease = _lease()

  with pytest.raises(task_queue.TaskBusinessFailure):
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), lease)

  assert fake_resource_slot == [(task_queue.RESOURCE_ANALYSIS, lease)]


async def test_no_slot_available_requeues_without_consuming_an_attempt_and_never_runs(monkeypatch, fake_run_analysis):
  async def fake_acquire_none_free(resource, lease):
    return False
  monkeypatch.setattr(task_queue, "acquire_resource_slot", fake_acquire_none_free)
  released = []
  monkeypatch.setattr(task_queue, "release_resource_slot", lambda r, l: released.append(1))

  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await clipper_task_handler.handle_clipper_analysis(_task_for_business_failure(), _lease())

  assert fake_run_analysis == []  # jamais commencé à travailler
  assert released == []  # jamais acquis -> rien à relâcher


# ── handle_clipper_transcribe_extract (brief phase C, tâche 5, 2026-11-18) ──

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

  await clipper_task_handler.handle_clipper_transcribe_extract(_extract_task(), _lease())  # ne doit pas lever


# ── Annulation réelle (brief, suite tâche 6, 2026-11-18) ────────────────────

async def test_cancel_hook_marks_the_source_cancelled_without_touching_files(monkeypatch):
  calls = []
  async def fake_update_source(source_id, **kwargs):
    calls.append((source_id, kwargs))
  monkeypatch.setattr(clipper_store, "update_source", fake_update_source)

  await clipper_task_handler.handle_clipper_analysis_cancelled(_task_for_business_failure())

  assert calls == [("s1", {"status": clipper_store.CANCELLED, "message": "Analyse annulée."})]


async def test_cancel_hook_is_registered_for_the_clipper_analysis_task_type():
  assert clipper_task_handler.TASK_CANCEL_HOOKS[clipper_task_handler.TASK_TYPE] is (
    clipper_task_handler.handle_clipper_analysis_cancelled
  )
