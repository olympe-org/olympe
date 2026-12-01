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
  job_store._said.clear()
  job_store.set_progress_reporter(None)
  yield
  job_store._said.clear()
  job_store.set_progress_reporter(None)


async def test_update_job_does_not_report_when_no_reporter_is_set():
  job_store.update_job("job-1", status="downloading", message="en cours")


async def test_update_job_reports_status_and_message_when_a_reporter_is_set():
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)

  job_store.update_job("job-1", status="downloading", message="Téléchargement en cours...")

  assert reporter.calls == [{"status": "downloading", "message": "Téléchargement en cours..."}]


async def test_a_write_without_status_keeps_the_last_one_said():
  """Real bug: a progress-only write sent `status: null`, and tracking went back to "queued"."""
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)
  job_store.update_job("job-1", status="downloading", message="en cours")
  job_store.set_fraction("job-1", 0.855)

  job_store.update_job("job-1")

  assert reporter.calls[-1] == {"status": "downloading", "message": "en cours", "progress": 0.855}
  job_store.set_fraction("job-1", None)                   # the job is over: forgotten
  job_store.update_job("job-1")
  assert reporter.calls[-1] == {"status": None, "message": None}


async def test_set_progress_reporter_none_disables_reporting():
  reporter = _FakeReporter()
  job_store.set_progress_reporter(reporter)
  job_store.set_progress_reporter(None)

  job_store.update_job("job-1", status="downloading")

  assert reporter.calls == []
