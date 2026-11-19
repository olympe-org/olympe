"""L'analyse ne télécharge plus le brut 1080p : seulement les variantes natives
360p et 720p. Un téléchargement 1080p TRANSITOIRE ne sert que de repli quand
une variante native n'existe pas (ex. vidéo verticale), et il est supprimé."""
import os

import pytest

from app import clipper_store
from app.services import clipper_pipeline as pipeline
from app.storage import paths

pytestmark = pytest.mark.asyncio


@pytest.fixture
def fakes(monkeypatch):
  calls = {"variants": [], "raw": [], "steps": []}

  async def update_source(*a, **kw):
    pass

  async def step_start(source_id, step):
    calls["steps"].append(("start", step))

  async def step_done(source_id, step, message=None):
    calls["steps"].append(("done", step))

  async def should_whole(*a, **kw):
    return False, None

  monkeypatch.setattr(clipper_store, "update_source", update_source)
  monkeypatch.setattr(clipper_store, "step_start", step_start)
  monkeypatch.setattr(clipper_store, "step_done", step_done)
  monkeypatch.setattr(pipeline, "_should_download_whole_video", should_whole)

  async def raw_download(source_id, url, work_dir, *a, **kw):
    calls["raw"].append(work_dir)
    path = os.path.join(work_dir, "fallback.mp4")
    open(path, "wb").write(b"video")
    return path
  monkeypatch.setattr(pipeline, "_download_raw_with_retries", raw_download)
  return calls


def _variants(monkeypatch, calls, unavailable=()):
  async def one_variant(source_id, url, work_dir, start, end, audio_language, apply_proxy, use_whole, duration,
                        max_height, faststart=False, label="download"):
    calls["variants"].append(max_height)
    if max_height in unavailable:
      raise RuntimeError("format indisponible")
    path = os.path.join(work_dir, f"{max_height}.mp4")
    open(path, "wb").write(b"video")
    return path
  monkeypatch.setattr(pipeline, "_download_one_variant", one_variant)


async def test_normal_case_downloads_only_native_360p_and_720p(fakes, monkeypatch, tmp_path):
  _variants(monkeypatch, fakes)
  task, low, proxy = await pipeline._start_youtube_variant_downloads(
    "s1", str(tmp_path), "https://youtu.be/x", 0.0, 60.0, str(tmp_path / "source.mp4"), None,
  )
  assert task is None                          # aucun téléchargement de repli
  assert sorted(fakes["variants"]) == [360, 720]
  assert fakes["raw"] == []                    # jamais de 1080p
  assert low.endswith("360.mp4") and proxy.endswith("720.mp4")
  assert ("done", "download") in fakes["steps"]


async def test_missing_native_720p_starts_a_transient_fallback(fakes, monkeypatch, tmp_path):
  _variants(monkeypatch, fakes, unavailable=(720,))
  source = tmp_path / "tmp" / "source.mp4"
  task, low, proxy = await pipeline._start_youtube_variant_downloads(
    "s1", str(tmp_path), "https://youtu.be/x", 0.0, 60.0, str(source), None,
  )
  assert proxy is None and low is not None
  assert task is not None
  await task
  assert source.is_file()                      # le fichier de repli est placé dans le dossier temporaire
  assert len(fakes["raw"]) == 1


async def test_already_valid_variants_are_not_downloaded_again(fakes, monkeypatch, tmp_path):
  _variants(monkeypatch, fakes)
  task, low, proxy = await pipeline._start_youtube_variant_downloads(
    "s1", str(tmp_path), "https://youtu.be/x", 0.0, 60.0, str(tmp_path / "source.mp4"), None,
    need_lowres_native=False, need_proxy_native=True,
  )
  assert fakes["variants"] == [720] and task is None and low is None and proxy is not None


async def test_the_source_folder_layout_has_no_raw_file(storage_base):
  names = {os.path.basename(p) for p in (
    paths.proxy_path("s"), paths.lowres_path("s"), paths.audio_path("s"),
  )}
  assert names == {"proxy.mp4", "lowres.mp4", "audio.mp3"}
  assert not hasattr(paths, "raw_path")
