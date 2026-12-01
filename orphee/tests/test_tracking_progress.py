"""A readable step label, the queue position and the estimated time left (app/tracking_progress.py):
pure functions plus `describe` with a simulated queue."""
from datetime import datetime, timedelta, timezone

import pytest

from app import task_queue, tracking_progress
from app.tracking_progress import (
  current_analysis_step, estimate_remaining, ordinal_fr, queue_label, round_eta, step_label,
)
from patching import patch_package

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


# ── Labels ───────────────────────────────────────────────────────────────────

def test_french_ordinals_and_queue_label():
  assert [ordinal_fr(n) for n in (1, 2, 3, 11)] == ["1er", "2e", "3e", "11e"]
  assert queue_label(2) == "En attente, 2e dans la file"
  assert queue_label(1) == "En attente, 1er dans la file"
  assert queue_label(None) == "En attente"


def test_an_analysis_shows_the_step_it_is_on():
  steps = {"download": {"status": "done"}, "lowres_audio": {"status": "done"}, "gemini": {"status": "running"}}
  assert current_analysis_step(steps) == "gemini"
  assert step_label("analysis", "running", "analyzing", {"steps": steps}) == "Repérage des meilleurs moments"


def test_without_a_running_step_the_first_unfinished_one_is_shown():
  steps = {"download": {"status": "done"}, "lowres_audio": {"status": "done"}, "gemini": {"status": "done"}, "whisper": {"status": "pending"}}
  assert step_label("analysis", "running", "analyzing", {"steps": steps}) == "Transcription de l'audio"


def test_every_analysis_step_has_a_label():
  from app import clipper_store
  assert set(clipper_store.ALL_STEPS) == set(tracking_progress.ANALYSIS_STEP_LABELS)


@pytest.mark.parametrize("kind, phase, label", [
  ("download", "downloading", "Téléchargement de la vidéo"),
  ("download", "processing", "Finalisation de la vidéo"),
  ("render", "preparing", "Préparation des vidéos sources"),
  ("render", "rendering", "Montage et classement"),
  ("source_files", "preparing", "Préparation de la vidéo"),
])
def test_running_labels(kind, phase, label):
  assert step_label(kind, "running", phase, {}) == label


def test_queued_and_terminal_labels():
  assert step_label("render", "queued", "queued", {}, position=2) == "En attente, 2e dans la file"
  assert step_label("analysis", "done", "analyzed", {}) == "Analyse terminée"
  assert step_label("render", "failed", "failed", {}) == "Le montage a échoué"
  assert step_label("download", "cancelled", "cancelled", {}) == "Téléchargement annulé"


# ── Estimation ──────────────────────────────────────────────────────────────

def test_eta_rounding_goes_up_by_coarser_steps():
  assert [round_eta(s) for s in (0, 1, 5, 6, 59, 61, 299, 301, 400)] == [0, 5, 5, 10, 60, 70, 300, 330, 420]


def test_queued_estimate_counts_the_tasks_ahead_and_the_workers():
  assert estimate_remaining("queued", None, None, NOW, 100.0, 3, 2) == 150.0     # 3 × 100 s / 2 workers
  assert estimate_remaining("queued", None, None, NOW, 100.0, None, 1) == 100.0


def test_running_estimate_uses_progress_when_known():
  assert estimate_remaining("running", 0.25, NOW, NOW, 200.0, None, 2) == 150.0


def test_running_estimate_without_progress_subtracts_elapsed_time_but_never_hits_zero():
  assert estimate_remaining("running", None, NOW - timedelta(seconds=60), NOW, 200.0, None, 2) == 140.0
  assert estimate_remaining("running", None, NOW - timedelta(seconds=900), NOW, 200.0, None, 2) == pytest.approx(20.0)


def test_finished_tasks_have_no_estimate():
  assert estimate_remaining("done", 1.0, NOW, NOW, 100.0, None, 1) is None


# ── describe (simulated queue) ───────────────────────────────────────────────

@pytest.fixture
def queue(monkeypatch):
  from app import config
  monkeypatch.setattr(config, "WORKER_CONCURRENCY", 2)
  state = {"task": None, "position": None}

  async def latest(entity_type, entity_id):
    state["asked"] = (entity_type, entity_id)
    return state["task"]

  async def position(task_id):
    return state["position"]

  async def typical(kind):
    return 120.0

  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", latest)
  patch_package(monkeypatch, task_queue, "queue_position", position)
  monkeypatch.setattr(tracking_progress, "typical_duration", typical)
  return state


async def test_a_waiting_task_reports_its_position_label_and_estimate(queue):
  queue["task"], queue["position"] = {"id": "t1", "status": "queued", "started_at": None}, 2
  info = await tracking_progress.describe("render", "r1", "queued", "queued", None, {})
  assert queue["asked"] == ("montage_render", "r1")
  assert info == {"step": "En attente, 2e dans la file", "queue": {"position": 2, "label": "En attente, 2e dans la file"}, "eta_seconds": 120}


async def test_a_running_task_has_a_step_and_no_queue(queue):
  queue["task"] = {"id": "t1", "status": "running", "started_at": datetime.now(timezone.utc) - timedelta(seconds=30)}
  info = await tracking_progress.describe("render", "r1", "running", "rendering", 0.5, {})
  assert info == {"step": "Montage et classement", "queue": None, "eta_seconds": 60}


async def test_an_old_record_without_a_queue_task_falls_back_on_its_own_status(queue):
  info = await tracking_progress.describe("download", "j1", "queued", "pending", None, {})
  assert info["step"] == "En attente" and info["queue"] == {"position": None, "label": "En attente"}


async def test_a_terminal_task_has_neither_queue_nor_estimate(queue):
  info = await tracking_progress.describe("analysis", "s1", "done", "analyzed", 1.0, {})
  assert info == {"step": "Analyse terminée", "queue": None, "eta_seconds": None}
  assert "asked" not in queue                                            # the queue is not even asked


async def test_an_unreadable_queue_never_breaks_tracking(monkeypatch):
  async def broken(*args):
    raise RuntimeError("base indisponible")

  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", broken)
  info = await tracking_progress.describe("render", "r1", "running", "rendering", 0.1, {})
  assert info == {"step": "Montage et classement", "queue": None, "eta_seconds": None}
