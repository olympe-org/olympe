"""Les tâches de la file réservent leur espace disque avant de démarrer, d'après
la durée réelle de ce qu'elles traitent."""
import pytest

from app import admin_settings, clipper_task_handler as clipper_handler, montage_task_handler, task_queue
from app import video_download_task_handler as download_handler
from app.storage import reservations
from app.storage.settings import MB

import montage_store_fake
from montage_fixtures import clip, scene

pytestmark = pytest.mark.asyncio
LEASE = task_queue.TaskLease("t1", "w", 1)


def _async(value):
  async def f(*a, **kw):
    return value
  return f


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())


async def test_a_render_reserves_for_its_output_and_its_downloaded_segments(monkeypatch, reserved):
  store = montage_store_fake.install(monkeypatch)
  batch = await store.create_batch("u1", None, "t")
  scene_row = await store.create_scene("u1", scene(clips=[clip(0, 30), clip(100, 130)]))     # 60 s de vidéo
  render = await store.create_render("u1", batch["id"], scene_row["id"], None, None)
  ran = []
  monkeypatch.setattr(montage_task_handler, "run_render", lambda rid, lease: ran.append(rid) or _async(None)())
  await montage_task_handler.handle_montage_render(
    {"id": "t1", "payload": {"render_id": render["id"]}, "attempt": 1, "max_attempts": 3}, LEASE)
  (kind, needed), = reserved
  assert kind == "montage_render" and ran == [render["id"]]
  assert needed >= 60 / 60 * 55 * MB                             # au moins le coefficient mesuré pour 1 minute


async def test_a_render_without_disk_space_goes_back_to_the_queue_with_its_status_untouched(monkeypatch):
  store = montage_store_fake.install(monkeypatch)
  batch = await store.create_batch("u1", None, "t")
  scene_row = await store.create_scene("u1", scene(clips=[clip(0, 10)]))
  render = await store.create_render("u1", batch["id"], scene_row["id"], None, None)
  from contextlib import asynccontextmanager

  @asynccontextmanager
  async def full_disk(lease, kind, needed):
    raise task_queue.TaskRequeueWithoutAttempt("Espace disque insuffisant", 60)
    yield
  monkeypatch.setattr(reservations, "reservation", full_disk)
  monkeypatch.setattr(montage_task_handler, "run_render", lambda *a: pytest.fail("ne doit pas démarrer"))
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await montage_task_handler.handle_montage_render(
      {"id": "t1", "payload": {"render_id": render["id"]}, "attempt": 1, "max_attempts": 3}, LEASE)
  assert store.renders[render["id"]]["status"] == "queued"        # pas d'échec, pas de tentative consommée


async def test_an_analysis_reserves_more_without_native_variants(monkeypatch, reserved):
  monkeypatch.setattr(clipper_handler, "_run_clipper_analysis", _async(None))
  base = {"requested_start": 0, "requested_end": 3600}
  await clipper_handler.handle_clipper_analysis({"payload": {**base, "platform": "youtube"}}, LEASE)
  await clipper_handler.handle_clipper_analysis({"payload": {**base, "platform": "twitch"}}, LEASE)
  (kind1, youtube), (kind2, twitch) = reserved
  assert kind1 == kind2 == "analysis" and twitch > youtube > 0


async def test_a_simple_download_reserves_from_its_duration(monkeypatch, reserved):
  monkeypatch.setattr(download_handler, "_run_video_download", _async(None))
  await download_handler.handle_video_download({"payload": {"job_id": "j", "duration": 600}}, LEASE)
  await download_handler.handle_video_download({"payload": {"job_id": "j"}}, LEASE)       # durée inconnue : valeur par défaut
  assert [k for k, _ in reserved] == ["video_download"] * 2 and reserved[0][1] > 0 and reserved[1][1] > 0
