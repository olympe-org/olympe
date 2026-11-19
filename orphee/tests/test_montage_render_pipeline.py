"""Phase M4 — préparation des sources, tâche de rendu sur la file, lots et
mail unique. Téléchargements SIMULÉS (copie d'une vidéo générée localement
par ffmpeg) : jamais de réseau ; ffmpeg et ffprobe, eux, tournent pour de vrai."""
import asyncio
import os
import shutil
import subprocess

import pytest

from app import admin_settings, clipper_store, montage_task_handler, task_queue
from app.montage import source_prep
from app.storage import paths
from app.montage.segments import Segment, SegmentRequest, plan_segments
from app.services import email as email_service
from app.services.clipper_errors import ClipperError

import montage_store_fake
from montage_fixtures import clip, scene, text

pytestmark = pytest.mark.asyncio


def _async(value):
  async def f(*a, **kw):
    return value
  return f


# ── Regroupement des téléchargements ────────────────────────────────────────

async def test_close_extracts_of_the_same_video_share_one_segment():
  requests = [SegmentRequest(0, "u1", 100, 110), SegmentRequest(1, "u1", 130, 140), SegmentRequest(2, "u1", 500, 510),
              SegmentRequest(3, "u2", 100, 110)]
  assert plan_segments(requests, margin=3, merge_gap=30) == [
    Segment("u1", 97, 143, (0, 1)), Segment("u1", 497, 513, (2,)), Segment("u2", 97, 113, (3,)),
  ]


async def test_segment_margin_never_goes_below_zero():
  assert plan_segments([SegmentRequest(0, "u", 1, 5)], margin=3, merge_gap=0)[0].start == 0


# ── Tâche de file ───────────────────────────────────────────────────────────

LEASE = task_queue.TaskLease(task_id="t1", worker_id="w", lease_token=1)


@pytest.fixture
def store(monkeypatch):
  fake = montage_store_fake.install(monkeypatch)
  monkeypatch.setattr(admin_settings, "get_effective", _async(False))
  return fake


@pytest.fixture
def mails(monkeypatch):
  sent = []
  monkeypatch.setattr(montage_task_handler, "send_montage_batch_report",
                      lambda user_id, title, renders: sent.append((user_id, title, [r["status"] for r in renders])) or _async(None)())
  return sent


async def _render_row(store, count=1):
  batch = await store.create_batch("u1", None, "Mon lot")
  scene_row = await store.create_scene("u1", scene())
  return batch, [await store.create_render("u1", batch["id"], scene_row["id"], None, None) for _ in range(count)]


def _task(render_id, attempt=1, max_attempts=3):
  return {"id": "t1", "payload": {"render_id": render_id}, "attempt": attempt, "max_attempts": max_attempts}


async def test_kill_switch_pauses_queued_renders_without_consuming_an_attempt(store, monkeypatch):
  _, (render,) = await _render_row(store)
  monkeypatch.setattr(admin_settings, "get_effective", _async(True))
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await montage_task_handler.handle_montage_render(_task(render["id"]), LEASE)
  assert store.renders[render["id"]]["status"] == "queued"


async def test_transient_failure_is_retried_not_failed(store, mails, monkeypatch):
  _, (render,) = await _render_row(store)
  async def boom(render_id, lease):
    raise ClipperError("PLATFORM_BLOCKED", "Plateforme bloquée")
  monkeypatch.setattr(montage_task_handler, "run_render", boom)
  with pytest.raises(task_queue.TaskBusinessFailure) as exc:
    await montage_task_handler.handle_montage_render(_task(render["id"], attempt=1), LEASE)
  assert exc.value.error_kind == "transient"
  assert store.renders[render["id"]]["status"] == "queued" and mails == []


async def test_last_attempt_fails_the_render_and_reports_the_batch_once(store, mails, monkeypatch):
  _, (render,) = await _render_row(store)
  async def boom(render_id, lease):
    raise ClipperError("RENDER_FAILED", "Le rendu vidéo a échoué.", action="Relance le rendu.")
  monkeypatch.setattr(montage_task_handler, "run_render", boom)
  with pytest.raises(task_queue.TaskBusinessFailure):
    await montage_task_handler.handle_montage_render(_task(render["id"], attempt=3), LEASE)
  row = store.renders[render["id"]]
  assert (row["status"], row["error_code"], row["error_action"]) == ("failed", "RENDER_FAILED", "Relance le rendu.")
  assert mails == [("u1", "Mon lot", ["failed"])]


async def test_unexpected_exception_becomes_an_internal_error(store, mails, monkeypatch):
  _, (render,) = await _render_row(store)
  async def boom(render_id, lease):
    raise ValueError("bug")
  monkeypatch.setattr(montage_task_handler, "run_render", boom)
  with pytest.raises(task_queue.TaskBusinessFailure):
    await montage_task_handler.handle_montage_render(_task(render["id"], attempt=3), LEASE)
  assert store.renders[render["id"]]["error_code"] == "INTERNAL"


async def test_batch_mail_waits_for_every_render_and_is_sent_once(store, mails, monkeypatch):
  _, (first, second) = await _render_row(store, count=2)

  async def succeed(render_id, lease):
    await store.update_render(render_id, status="done")
  monkeypatch.setattr(montage_task_handler, "run_render", succeed)

  await montage_task_handler.handle_montage_render(_task(first["id"]), LEASE)
  assert mails == []  # le second n'est pas fini
  await montage_task_handler.handle_montage_render_cancelled(_task(second["id"]))
  assert mails == [("u1", "Mon lot", ["done", "cancelled"])]
  await montage_task_handler.finalize_batch_if_complete(first["batch_id"])
  assert len(mails) == 1


async def test_batch_email_content_lists_successes_with_links_and_failures_with_action():
  html = email_service.montage_batch_email_html("Lot", [
    {"id": "r1", "status": "done", "title": "Super clip", "duration_seconds": 42},
    {"id": "r2", "status": "failed", "title": "Raté", "error": "Plateforme bloquée", "error_action": "Réessaie plus tard."},
  ])
  assert "1 vidéo(s) prête(s) sur 2" in html and "/montage/videos/r1/file?token=" in html
  assert "Plateforme bloquée" in html and "Réessaie plus tard." in html


# ── Rendu de bout en bout (ffmpeg réel, sources simulées) ───────────────────

@pytest.fixture(scope="module")
def source_video(tmp_path_factory) -> str:
  path = str(tmp_path_factory.mktemp("src") / "source.mp4")
  subprocess.run([
    "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=12",
    "-f", "lavfi", "-i", "sine=f=440:d=12", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", path,
  ], check=True)
  return path


async def test_full_render_downloads_each_segment_and_merges_close_url_extracts(store, mails, monkeypatch, tmp_path, source_video):
  downloads = []

  async def fake_download(job_id, url, out_dir, **kw):
    downloads.append((url, kw["start_time"], kw["duration"]))
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, "dl.mp4")
    shutil.copy(source_video, target)
    return target, True

  monkeypatch.setattr(source_prep.yt_dlp, "download", fake_download)
  monkeypatch.setattr(source_prep.yt_dlp, "get_video_info", _async({"title": "Vidéo web", "channel": "Chaîne web"}))
  monkeypatch.setattr(source_prep, "record_pi_download_outcome", _async(None))
  slots = []
  monkeypatch.setattr(task_queue, "circuit_breaker_may_proceed", _async(True))
  monkeypatch.setattr(task_queue, "acquire_resource_slot", lambda name, lease: slots.append(name) or _async(True)())
  monkeypatch.setattr(task_queue, "release_resource_slot", _async(None))
  monkeypatch.setattr(clipper_store, "db_get_moment_for_montage", _async({
    "id": "m1", "user_id": "u1", "source_id": "s1", "url": "https://youtu.be/abc", "platform": "youtube",
    "channel_name": "Chaîne clipper", "proxy_path": source_video, "requested_start_seconds": 100.0,
    "requested_end_seconds": 112.0, "purged_at": None, "audio_language_used": "fr", "publish_title": "Titre Gemini",
    "publish_description": "Desc", "publish_hashtags": ["#a"], "verify_status": None,
  }))

  payload = scene(texts=[text("t", "{{title}}")], clips=[
    clip(102, 104, source_type="moment"),
    clip(1, 2.5, transition_in={"type": "fade", "duration": 0.5}),
    clip(4, 5),
  ])
  batch = await store.create_batch("u1", None, "Bout en bout")
  scene_row = await store.create_scene("u1", payload)
  render = await store.create_render("u1", batch["id"], scene_row["id"], None, None)

  await montage_task_handler.handle_montage_render(_task(render["id"]), LEASE)

  row = store.renders[render["id"]]
  assert row["status"] == "done", row
  # Aucun brut local : l'extrait du moment est téléchargé (1080p, son propre segment) ;
  # les deux extraits url proches, eux, partagent un seul segment.
  assert len(downloads) == 2
  assert slots == [task_queue.RESOURCE_FFMPEG_CPU]  # le créneau ffmpeg_cpu est enfin consommé
  assert os.path.isfile(row["output_path"]) and os.path.isfile(row["thumbnail_path"])
  assert (row["width"], row["height"]) == (1080, 1920)
  assert float(row["duration_seconds"]) == pytest.approx(4.0)
  assert row["credits"] == [{"channel": "Chaîne clipper", "url": "https://youtu.be/abc"},
                            {"channel": "Chaîne web", "url": "https://www.youtube.com/watch?v=abc"}]
  assert row["output_path"] == paths.render_final_path(render["id"])  # rangé sous renders/{id}/
  assert not os.path.exists(paths.tmp_dir(LEASE.task_id))  # intermédiaires nettoyés (dossier temporaire supprimé)
  assert mails == [("u1", "Bout en bout", ["done"])]


async def test_prepared_clips_are_reused_on_resume(monkeypatch, tmp_path, source_video):
  work_dir = str(tmp_path / "w")
  os.makedirs(os.path.join(work_dir, "clips"))
  shutil.copy(source_video, source_prep.clip_path(work_dir, 0))
  monkeypatch.setattr(source_prep.yt_dlp, "download", lambda *a, **kw: pytest.fail("retéléchargé"))
  monkeypatch.setattr(source_prep.yt_dlp, "get_video_info", _async({}))
  from app.montage.limits import SceneLimits
  from app.montage.validation import parse_scene
  parsed = parse_scene(scene(clips=[clip(0, 2)]), SceneLimits())
  prepared = await source_prep.prepare_clips(parsed, {"id": "u1", "is_admin": False}, work_dir, "k", None)
  assert prepared[0].media.path == source_prep.clip_path(work_dir, 0)
