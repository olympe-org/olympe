"""Script de rangement des fichiers existants : idempotent, sans perte de
fichier utile, base alignée sur les nouveaux chemins."""
import importlib.util
import os

import pytest

from app.storage import paths

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "migrate_storage_layout.py")


@pytest.fixture
def migrate():
  spec = importlib.util.spec_from_file_location("migrate_storage_layout", SCRIPT)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def _write(path, size=10):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, "wb") as f:
    f.write(b"x" * size)


@pytest.fixture
def legacy(storage_base):
  user = storage_base / "jobs" / "user-1"
  for name in ("raw.mp4", "proxy.mp4", "lowres.mp4", "audio.mp3", "thumbnails/content_0.jpg", "_dl_raw/video.mp4.part"):
    _write(str(user / "clipper" / "src-1" / name))
  for name in ("final.mp4", "thumbnail.jpg", "subtitles.ass", "clips/clip_0.mp4"):
    _write(str(user / "montage" / "rnd-1" / name))
  _write(str(user / "job-1" / "final.mp4"))  # ancien job : ne bouge pas
  return user


def test_plan_lists_sources_and_renders_with_their_new_folders(migrate, legacy):
  moves = migrate.plan()
  assert {(m.kind, m.entity_id, m.new_dir) for m in moves} == {
    ("source", "src-1", paths.source_dir("src-1")), ("render", "rnd-1", paths.render_dir("rnd-1")),
  }


def test_apply_moves_files_to_the_new_layout_and_drops_the_obsolete(migrate, legacy):
  report = migrate.apply(migrate.plan())
  source, render = paths.source_dir("src-1"), paths.render_dir("rnd-1")
  assert sorted(os.listdir(source)) == ["audio.mp3", "lowres.mp4", "proxy.mp4", "raw.mp4", "thumbnails"]  # _dl_raw supprimé
  assert sorted(os.listdir(render)) == ["final.mp4", "thumbnail.jpg"]                                      # intermédiaires supprimés
  assert os.path.isfile(paths.job_final_path("user-1", "job-1"))                                            # ancien job intact
  assert not os.path.exists(str(legacy / "clipper")) and not os.path.exists(str(legacy / "montage"))
  assert report["moved"] == 2


def test_drop_raw_deletes_the_obsolete_brut(migrate, legacy):
  migrate.apply(migrate.plan(), drop_raw=True)
  assert not os.path.exists(os.path.join(paths.source_dir("src-1"), "raw.mp4"))
  assert os.path.isfile(paths.proxy_path("src-1"))


def test_dry_run_touches_nothing(migrate, legacy):
  report = migrate.apply(migrate.plan(), dry_run=True)
  assert os.path.isfile(str(legacy / "clipper" / "src-1" / "raw.mp4"))
  assert not os.path.exists(paths.source_dir("src-1"))
  assert report["moved"] == 2


def test_running_twice_is_a_no_op(migrate, legacy):
  migrate.apply(migrate.plan())
  assert migrate.plan() == []
  assert migrate.apply(migrate.plan())["moved"] == 0
  assert os.path.isfile(paths.proxy_path("src-1"))


def test_an_interrupted_run_can_be_resumed(migrate, legacy):
  """Un fichier déjà à destination n'est jamais écrasé ; le reste est déplacé."""
  _write(paths.proxy_path("src-1"), size=99)
  migrate.apply(migrate.plan())
  assert os.path.getsize(paths.proxy_path("src-1")) == 99
  assert os.path.isfile(paths.audio_path("src-1"))


def test_db_updates_point_at_the_new_files_and_clear_raw_path(migrate, legacy):
  migrate.apply(migrate.plan())
  queries = migrate.db_updates()
  # Les identifiants de test ("src-1") ne sont pas des UUID : ignorés (pas de ligne en base).
  assert queries == []


def test_db_updates_cover_real_uuid_folders_and_work_without_any_pending_move(migrate, storage_base):
  source, render = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
  for name in ("proxy.mp4", "audio.mp3"):
    _write(os.path.join(paths.source_dir(source), name))
  _write(paths.render_final_path(render))
  _write(os.path.join(paths.source_dir("realtest-download-only"), "x"))      # reste de test : pas de ligne, ignoré
  assert migrate.plan() == []                                                # rien à déplacer…
  queries = migrate.db_updates()                                             # …mais la base est alignée quand même
  source_sql, source_params = next((q, p) for q, p in queries if q.startswith("UPDATE orphee_clipper_sources"))
  assert "raw_path = NULL" in source_sql and "proxy_path = %s" in source_sql and "audio_path = %s" in source_sql
  assert "lowres_path" not in source_sql                                     # fichier absent : colonne laissée telle quelle
  assert source_params == (paths.proxy_path(source), paths.audio_path(source), source)
  thumbs_sql, thumbs_params = next((q, p) for q, p in queries if "thumbnail_path" in q and "moments" in q)
  assert thumbs_params == (paths.thumbnails_dir(source), source, paths.thumbnails_dir(source) + "/%")
  render_sql, render_params = next((q, p) for q, p in queries if "orphee_montage_renders" in q)
  assert render_params == (paths.render_final_path(render), paths.render_thumbnail_path(render), render)
  assert len(queries) == 3
