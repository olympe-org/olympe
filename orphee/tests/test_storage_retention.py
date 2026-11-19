"""Rétention (app/storage/retention.py) : ce qui est supprimable, ce qui ne
l'est jamais, et le marquage en base. Base simulée (fetch_one/fetch_all) :
la sémantique SQL réelle est vérifiée dans test_storage_retention_db.py."""
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.storage import fsops, paths, retention

pytestmark = pytest.mark.asyncio


def _write(path, size=10):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, "wb") as f:
    f.write(b"x" * size)


def _age(path, hours):
  old = time.time() - hours * 3600
  os.utime(path, (old, old))
  if os.path.isdir(path):
    for name in os.listdir(path):
      os.utime(os.path.join(path, name), (old, old))


@pytest.fixture
def db(monkeypatch):
  """Remplace fetch_one/fetch_all : enregistre les écritures, sert `tasks`/`known`."""
  state = {"writes": [], "tasks": [], "known": {}}

  async def fetch_one(query, params=()):
    state["writes"].append((" ".join(query.split()), params))
    return {"id": "x"}

  async def fetch_all(query, params=()):
    if "orphee_tasks" in query:
      return [t for t in state["tasks"] if str(t["id"]) in params[0]]
    for table, ids in state["known"].items():
      if table in query:
        return [{"id": i} for i in ids if i in params[0]]
    return []

  monkeypatch.setattr(retention, "fetch_one", fetch_one)
  monkeypatch.setattr(retention, "fetch_all", fetch_all)
  return state


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
  monkeypatch.setattr(fsops, "_log", lambda message: None)


# ── Sources : proxy, audio, 360p ────────────────────────────────────────────

async def test_expiring_a_source_removes_every_video_file_but_keeps_the_thumbnails(db):
  for name in ("proxy.mp4", "audio.mp3", "lowres.mp4", "raw.mp4", "thumbnails/content_0.jpg"):
    _write(os.path.join(paths.source_dir("s1"), name), 100)
  result = await retention.purge_source_files([{"id": "s1"}], retention.REASON_EXPIRED)

  assert sorted(os.listdir(paths.source_dir("s1"))) == ["thumbnails"]
  assert os.path.isfile(os.path.join(paths.thumbnails_dir("s1"), "content_0.jpg"))
  assert result.freed_bytes == 400 and [i.kind for i in result.items] == ["source_files"]
  sql, params = db["writes"][0]
  assert "purged_at = now()" in sql and "proxy_path = NULL" in sql and "restore_requested_at = NULL" in sql
  assert params == ("expired", "s1")


async def test_dry_run_reports_the_space_but_deletes_and_marks_nothing(db):
  _write(paths.proxy_path("s1"), 500)
  result = await retention.purge_source_files([{"id": "s1"}], retention.REASON_ADMIN, dry_run=True)
  assert os.path.isfile(paths.proxy_path("s1"))
  assert result.dry_run and result.freed_bytes == 500
  assert db["writes"] == []


async def test_a_failed_deletion_never_marks_the_row_and_is_reported(db, monkeypatch):
  _write(paths.proxy_path("s1"), 500)
  def refuse(path, reason):
    raise OSError("read-only")
  monkeypatch.setattr(fsops, "delete_path", refuse)
  result = await retention.purge_source_files([{"id": "s1"}], retention.REASON_EXPIRED)
  assert db["writes"] == []                      # purged_at jamais posé : le prochain passage retentera
  assert result.items == [] and "read-only" in result.failures[0]


async def test_a_source_without_any_file_is_still_marked(db):
  result = await retention.purge_source_files([{"id": "never-produced"}], retention.REASON_EXPIRED)
  assert result.freed_bytes == 0 and len(db["writes"]) == 1


def test_source_files_state():
  assert retention.source_files_state({"purged_at": None}) == "ready"
  assert retention.source_files_state({"purged_at": "x", "restore_requested_at": None}) == "expired"
  assert retention.source_files_state({"purged_at": "x", "restore_requested_at": "y"}) == "preparing"


# ── Rendus : le fichier vidéo part, la miniature reste ──────────────────────

async def test_expiring_a_render_removes_final_mp4_only_and_marks_the_row(db):
  _write(paths.render_final_path("r1"), 1000)
  _write(paths.render_thumbnail_path("r1"), 20)
  result = await retention.purge_render_files([{"id": "r1"}], retention.REASON_EXPIRED, "expired")
  assert not os.path.exists(paths.render_final_path("r1")) and os.path.isfile(paths.render_thumbnail_path("r1"))
  assert result.freed_bytes == 1000
  sql, params = db["writes"][0]
  assert "file_state = %s" in sql and "output_path = NULL" in sql and "thumbnail_path" not in sql
  assert params == ("expired", "expired", "r1")


async def test_evicted_state_is_recorded(db):
  _write(paths.render_final_path("r1"))
  await retention.purge_render_files([{"id": "r1"}], "quota", "evicted")
  assert db["writes"][0][1] == ("evicted", "quota", "r1")


# ── Dossiers temporaires ────────────────────────────────────────────────────

def _task(task_id, status, ended_hours_ago=0):
  return {"id": task_id, "status": status, "ended": datetime.now(timezone.utc) - timedelta(hours=ended_hours_ago)}


async def test_tmp_folder_of_a_running_or_queued_task_is_never_a_candidate(db):
  for task_id, status in (("t-run", "running"), ("t-lease", "leased"), ("t-queue", "queued")):
    _write(os.path.join(paths.tmp_dir(task_id), "clips", "clip_0.mp4"))
    _age(paths.tmp_dir(task_id), 500)  # même très vieux
    db["tasks"].append(_task(task_id, status, 500))
  assert await retention.find_tmp_candidates(48, 24) == []
  assert await retention.find_tmp_candidates(48, 24, force_all_inactive=True) == []  # même en purge admin


async def test_failed_task_intermediates_are_kept_48_hours_for_the_resume(db):
  _write(os.path.join(paths.tmp_dir("t-fail"), "clips", "c.mp4"))
  db["tasks"].append(_task("t-fail", "failed", ended_hours_ago=47))
  assert await retention.find_tmp_candidates(48, 24) == []
  db["tasks"][0] = _task("t-fail", "failed", ended_hours_ago=49)
  candidates = await retention.find_tmp_candidates(48, 24)
  assert [os.path.basename(p) for p, _ in candidates] == ["t-fail"]


async def test_cancelled_task_follows_the_same_48_hour_rule(db):
  _write(os.path.join(paths.tmp_dir("t-cancel"), "f"))
  db["tasks"].append(_task("t-cancel", "cancelled", ended_hours_ago=60))
  assert len(await retention.find_tmp_candidates(48, 24)) == 1


async def test_succeeded_task_intermediates_are_useless(db):
  _write(os.path.join(paths.tmp_dir("t-ok"), "f"))
  db["tasks"].append(_task("t-ok", "done", 0))
  assert len(await retention.find_tmp_candidates(48, 24)) == 1


async def test_orphan_tmp_folder_waits_24_hours(db):
  _write(os.path.join(paths.tmp_dir("ghost"), "f"))
  assert await retention.find_tmp_candidates(48, 24) == []           # tout récent
  _age(paths.tmp_dir("ghost"), 25)
  assert [os.path.basename(p) for p, _ in await retention.find_tmp_candidates(48, 24)] == ["ghost"]


async def test_purge_tmp_deletes_and_dry_run_does_not(db):
  _write(os.path.join(paths.tmp_dir("t-ok"), "f"), 30)
  candidates = [(paths.tmp_dir("t-ok"), "test")]
  dry = await retention.purge_tmp(candidates, dry_run=True)
  assert os.path.isdir(paths.tmp_dir("t-ok")) and dry.freed_bytes == 30
  real = await retention.purge_tmp(candidates)
  assert not os.path.exists(paths.tmp_dir("t-ok")) and real.freed_bytes == 30


# ── Orphelins : fichiers sans ligne en base ─────────────────────────────────

async def test_source_folder_without_a_row_is_an_orphan_after_24_hours(db):
  db["known"]["orphee_clipper_sources"] = ["known-source"]
  _write(paths.proxy_path("known-source"))
  _write(paths.proxy_path("ghost-source"))
  _age(paths.source_dir("known-source"), 500)
  assert await retention.find_orphans(24) == []                       # le fantôme est trop récent
  _age(paths.source_dir("ghost-source"), 25)
  orphans = await retention.find_orphans(24)
  assert [(kind, os.path.basename(path)) for kind, path, _ in orphans] == [("source", "ghost-source")]


async def test_render_folder_with_a_row_is_never_an_orphan_even_if_its_file_is_marked_deleted(db):
  db["known"]["orphee_montage_renders"] = ["r-expired"]
  _write(paths.render_thumbnail_path("r-expired"))
  _write(paths.render_final_path("r-ghost"))
  _age(paths.render_dir("r-expired"), 900)
  _age(paths.render_dir("r-ghost"), 900)
  orphans = await retention.find_orphans(24)
  assert [os.path.basename(path) for _, path, _ in orphans] == ["r-ghost"]


async def test_force_ignores_the_grace_period_for_admin_purges(db):
  _write(paths.proxy_path("fresh-ghost"))
  assert len(await retention.find_orphans(24, force=True)) == 1


async def test_the_cleaner_never_looks_outside_its_three_roots(db, storage_base):
  """cookies.txt, tokens/, users.json... à la racine de /storage : jamais touchés."""
  for name in ("cookies.txt", "users.json", "tokens/yt.json", "jobs/u1/j1/final.mp4"):
    _write(str(storage_base / name))
    _age(str(storage_base / name), 9999)
  assert await retention.find_orphans(1) == [] and await retention.find_tmp_candidates(1, 1) == []


async def test_a_source_marked_deleted_but_still_holding_files_is_healed(db, monkeypatch):
  """Suppression interrompue ou fichiers déplacés après coup : la ligne dit
  « supprimé », le disque dit le contraire — le passage suivant tranche."""
  _write(paths.proxy_path("s-purged"), 100)
  _write(os.path.join(paths.thumbnails_dir("s-purged"), "c.jpg"), 5)
  _write(os.path.join(paths.source_dir("s-clean"), "thumbnails", "c.jpg"), 5)         # miniatures seules : rien à faire
  async def fetch_all(query, params=()):
    assert "purged_at IS NOT NULL" in query
    return [{"id": n} for n in params[0]]
  monkeypatch.setattr(retention, "fetch_all", fetch_all)
  assert [r["id"] for r in await retention.find_purged_with_files()] == ["s-purged"]
