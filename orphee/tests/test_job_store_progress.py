"""job_store.update_job reflète la progression vers un ProgressReporter posé
par set_progress_reporter (brief, suite tâche 6, 2026-11-18) — SANS changer
la signature d'aucun appelant existant (yt_dlp.download, montage/renderer.py).
Doit fonctionner même quand le job n'est PAS dans la mémoire de ce process
(cas d'un job exécuté par un worker séparé, le vrai problème à corriger)."""
import pytest

from app import job_store

pytestmark = pytest.mark.asyncio


class _FakeReporter:
  def __init__(self):
    self.calls = []

  def report_soon(self, progress):
    self.calls.append(progress)


@pytest.fixture(autouse=True)
def clear_state():
  job_store._jobs.clear()
  job_store.set_progress_reporter(None)
  yield
  job_store._jobs.clear()
  job_store.set_progress_reporter(None)


async def test_update_job_does_not_report_when_no_reporter_is_set():
  job_store.create_job("u1", "titre")
  job_id = next(iter(job_store._jobs))

  job_store.update_job(job_id, status="downloading", message="en cours")  # ne doit pas lever


async def test_update_job_reports_status_and_message_when_a_reporter_is_set():
  job_store.create_job("u1", "titre")
  job_id = next(iter(job_store._jobs))
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)

  job_store.update_job(job_id, status="downloading", message="Téléchargement en cours...")

  assert reporter.calls == [{"status": "downloading", "message": "Téléchargement en cours..."}]


async def test_update_job_reports_even_when_the_job_is_not_in_this_process_memory():
  """Le cas que ce mécanisme doit couvrir (brief, suite tâche 6,
  2026-11-18) : un job exécuté par un WORKER séparé n'a jamais été créé
  dans la mémoire de CE process (job_store._jobs) — update_job(job_id, ...)
  retourne None, mais doit tout de même refléter la progression."""
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)

  result = job_store.update_job("job-inconnu-ici", status="downloading", message="50%")

  assert result is None  # comportement inchangé pour l'appelant
  assert reporter.calls == [{"status": "downloading", "message": "50%"}]


async def test_update_job_falls_back_to_in_memory_fields_when_kwargs_omit_them():
  job_store.create_job("u1", "titre")
  job_id = next(iter(job_store._jobs))
  job_store.update_job(job_id, status="downloading", message="en cours")
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)

  job_store.update_job(job_id, title="nouveau titre")  # ni status ni message cette fois

  assert reporter.calls == [{"status": "downloading", "message": "en cours"}]


async def test_set_progress_reporter_none_disables_reporting():
  job_store.create_job("u1", "titre")
  job_id = next(iter(job_store._jobs))
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)
  job_store.set_progress_reporter(None)

  job_store.update_job(job_id, status="downloading")

  assert reporter.calls == []
