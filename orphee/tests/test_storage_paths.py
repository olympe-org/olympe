"""Arborescence centralisée (app/storage) : un seul module construit les
chemins, rien ne peut en sortir, et les opérations de fichiers sont
journalisées."""
import os

import pytest

from app.storage import fsops, paths


def test_every_path_lives_under_the_storage_base(storage_base):
  base = str(storage_base)
  built = [
    paths.source_dir("s1"), paths.proxy_path("s1"), paths.lowres_path("s1"), paths.audio_path("s1"),
    paths.thumbnails_dir("s1"), paths.source_work_dir("s1", "_dl_low"), paths.render_dir("r1"),
    paths.render_final_path("r1"), paths.render_thumbnail_path("r1"), paths.tmp_dir("t1"),
    paths.job_dir("u1", "j1"), paths.job_final_path("u1", "j1"), paths.job_metadata_path("u1", "j1"),
  ]
  assert all(p.startswith(base + os.sep) for p in built)


def test_layout_is_sources_renders_tmp_jobs(storage_base):
  assert paths.proxy_path("s1") == f"{storage_base}/sources/s1/proxy.mp4"
  assert paths.audio_path("s1") == f"{storage_base}/sources/s1/audio.mp3"
  assert paths.render_final_path("r1") == f"{storage_base}/renders/r1/final.mp4"
  assert paths.render_thumbnail_path("r1") == f"{storage_base}/renders/r1/thumbnail.jpg"
  assert paths.tmp_dir("t1") == f"{storage_base}/tmp/t1"
  assert paths.job_final_path("u1", "j1") == f"{storage_base}/jobs/u1/j1/final.mp4"


@pytest.mark.parametrize("bad", ["", ".", "..", "../etc", "a/b", "a\\b", "x\x00y"])
def test_an_identifier_can_never_escape_its_folder(bad):
  for build in (paths.source_dir, paths.render_dir, paths.tmp_dir):
    with pytest.raises(ValueError):
      build(bad)
  with pytest.raises(ValueError):
    paths.job_dir("u1", bad)


def test_is_under_storage_rejects_traversal_and_outside_paths(storage_base, tmp_path):
  inside = storage_base / "sources" / "s1" / "thumbnails" / "c.jpg"
  inside.parent.mkdir(parents=True)
  inside.write_bytes(b"x")
  outside = tmp_path / "outside.jpg"
  outside.write_bytes(b"x")
  assert paths.is_under_storage(str(inside))
  assert not paths.is_under_storage(str(outside))
  assert not paths.is_under_storage(str(storage_base / "sources" / ".." / ".." / "outside.jpg"))


def test_path_size_counts_files_of_a_folder_and_ignores_missing(tmp_path):
  (tmp_path / "a").mkdir()
  (tmp_path / "a" / "f1").write_bytes(b"x" * 100)
  (tmp_path / "a" / "f2").write_bytes(b"x" * 50)
  assert fsops.path_size(str(tmp_path / "a")) == 150
  assert fsops.path_size(str(tmp_path / "a" / "f1")) == 100
  assert fsops.path_size(str(tmp_path / "absent")) == 0


def test_delete_path_removes_reports_size_and_logs_reason(tmp_path, monkeypatch):
  logs = []
  monkeypatch.setattr(fsops, "_log", logs.append)
  target = tmp_path / "d"
  target.mkdir()
  (target / "f").write_bytes(b"x" * 10)
  assert fsops.delete_path(str(target), "test : expiré") == 10
  assert not target.exists()
  assert len(logs) == 1 and str(target) in logs[0] and "10 octets" in logs[0] and "test : expiré" in logs[0]


def test_delete_path_on_a_missing_path_frees_nothing_and_logs_nothing(tmp_path, monkeypatch):
  logs = []
  monkeypatch.setattr(fsops, "_log", logs.append)
  assert fsops.delete_path(str(tmp_path / "absent"), "x") == 0
  assert logs == []


def test_delete_path_raises_when_the_element_is_still_there(tmp_path, monkeypatch):
  """Même garde que l'ancien purge_source_dir : l'appelant ne doit jamais
  marquer la ligne en base comme supprimée si le fichier est toujours là."""
  target = tmp_path / "f"
  target.write_bytes(b"x")
  monkeypatch.setattr(os, "remove", lambda p: (_ for _ in ()).throw(PermissionError("read-only")))
  with pytest.raises(OSError):
    fsops.delete_path(str(target), "x")
  assert fsops.delete_quietly(str(target), "x") == 0  # la variante best-effort ne lève pas


def test_disk_usage_exposes_a_percentage(tmp_path):
  usage = fsops.disk_usage(str(tmp_path))
  assert usage.total > 0 and usage.used + usage.free == usage.total
  assert 0 <= usage.used_percent <= 100
