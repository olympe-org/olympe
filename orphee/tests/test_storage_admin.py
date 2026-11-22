"""Admin storage tools: admin only, purges with dry_run (the default), an audit log of real purges,
statistics, per-user limits. Simulated database; real files under tmp_path."""
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import admin_settings
from app.auth import require_auth
from app.routers import admin_storage
from app.storage import fsops, paths, quota, reservations, retention, stats
from app.storage.settings import GB

ADMIN = {"id": "a1", "is_admin": True, "username": "admin"}
USER = {"id": "u1", "is_admin": False, "username": "user"}


def _async(value):
  async def f(*a, **kw):
    return value
  return f


def _write(path, size):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  open(path, "wb").write(b"x" * size)


@pytest.fixture
def api(monkeypatch):
  state = {"user": ADMIN, "audit": [], "marked": []}
  app = FastAPI()
  app.include_router(admin_storage.router, prefix="/admin/storage")
  app.dependency_overrides[require_auth] = lambda: state["user"]
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr(admin_settings, "write_audit", lambda key, value, admin_id: state["audit"].append((key, value, admin_id)) or _async(None)())
  monkeypatch.setattr(retention, "mark_source_files_deleted", lambda sid, reason: state["marked"].append(("source", sid, reason)) or _async(None)())
  monkeypatch.setattr(retention, "mark_render_file_deleted", lambda rid, st, reason: state["marked"].append(("render", rid, st, reason)) or _async(None)())
  monkeypatch.setattr(fsops, "_log", lambda m: None)
  return state, TestClient(app)


ENDPOINTS = [
  ("get", "/admin/storage/stats", None), ("get", "/admin/storage/reservations", None), ("get", "/admin/storage/purges", None),
  ("post", "/admin/storage/purge/proxies", {}), ("post", "/admin/storage/purge/intermediates", {}),
  ("post", "/admin/storage/purge/expired-renders", {}), ("post", "/admin/storage/purge/user-renders", {"user_id": "u1"}),
  ("post", "/admin/storage/purge/orphans", {}), ("put", "/admin/storage/users/u1/limits", {"storage_quota_gb": 1}),
]


@pytest.mark.parametrize("method,url,body", ENDPOINTS)
def test_every_storage_admin_endpoint_is_forbidden_to_a_regular_user(api, method, url, body):
  state, client = api
  state["user"] = USER
  response = getattr(client, method)(url, **({"json": body} if body is not None else {}))
  assert response.status_code == 403


# ── Purges: dry_run by default, audit of real purges ─────────────────────────

@pytest.fixture
def sources(api, monkeypatch):
  _write(paths.proxy_path("s1"), 1000)
  _write(paths.audio_path("s1"), 100)
  _write(paths.proxy_path("s2"), 500)
  async def find(ttl, source_id=None, limit=None):
    assert ttl == 0                                          # no age condition
    return [{"id": s} for s in ("s1", "s2") if source_id in (None, s)]
  monkeypatch.setattr(retention, "find_expirable_sources", find)


def test_purge_defaults_to_a_simulation_that_deletes_and_logs_nothing(api, sources):
  state, client = api
  body = client.post("/admin/storage/purge/proxies", json={}).json()
  assert body["dry_run"] is True and body["freed_bytes"] == 1600 and body["count"] == 2
  assert os.path.isfile(paths.proxy_path("s1")) and state["audit"] == [] and state["marked"] == []


def test_a_real_purge_deletes_marks_rows_and_writes_the_audit_trail(api, sources):
  state, client = api
  body = client.post("/admin/storage/purge/proxies", json={"dry_run": False}).json()
  assert body["freed_bytes"] == 1600 and not os.path.exists(paths.proxy_path("s1")) and not os.path.exists(paths.audio_path("s1"))
  assert state["marked"] == [("source", "s1", "admin_purge"), ("source", "s2", "admin_purge")]
  (key, value, admin_id), = state["audit"]
  assert key == "storage_purge:proxies" and admin_id == "a1"
  assert value["freed_bytes"] == 1600 and value["count"] == 2 and value["scope"] == {"source_id": None}


def test_purge_one_source_only(api, sources):
  state, client = api
  body = client.post("/admin/storage/purge/proxies", json={"source_id": "s2", "dry_run": False}).json()
  assert body["freed_bytes"] == 500 and os.path.isfile(paths.proxy_path("s1")) and not os.path.exists(paths.proxy_path("s2"))


def test_purging_a_source_in_use_is_reported_not_done(api, monkeypatch):
  state, client = api
  monkeypatch.setattr(retention, "find_expirable_sources", lambda ttl, source_id=None, limit=None: _async([])())
  body = client.post("/admin/storage/purge/proxies", json={"source_id": "busy", "dry_run": False}).json()
  assert body["count"] == 0 and "tâche en cours" in body["note"]


def test_purge_intermediates_never_touches_running_tasks(api, monkeypatch):
  state, client = api
  _write(os.path.join(paths.tmp_dir("done-task"), "clips", "c.mp4"), 300)
  _write(os.path.join(paths.tmp_dir("running-task"), "clips", "c.mp4"), 300)
  async def fetch_all(query, params=()):
    return [{"id": "running-task", "status": "running", "ended": None}]
  monkeypatch.setattr(retention, "fetch_all", fetch_all)
  body = client.post("/admin/storage/purge/intermediates", json={"dry_run": False}).json()
  assert os.path.exists(paths.tmp_dir("running-task")) and not os.path.exists(paths.tmp_dir("done-task"))
  assert body["freed_bytes"] == 300 and state["audit"][0][0] == "storage_purge:intermediates"


def test_purge_expired_renders_uses_the_retention_ttl(api, monkeypatch):
  state, client = api
  _write(paths.render_final_path("r1"), 700)
  _write(paths.render_thumbnail_path("r1"), 5)
  seen = {}
  async def find(ttl_days, **kw):
    seen["ttl"] = ttl_days
    return [{"id": "r1"}]
  monkeypatch.setattr(retention, "find_expired_renders", find)
  monkeypatch.setattr(retention, "find_expired_jobs", _async([]))
  body = client.post("/admin/storage/purge/expired-renders", json={"dry_run": False}).json()
  assert seen["ttl"] == 30 and body["freed_bytes"] == 700 and os.path.isfile(paths.render_thumbnail_path("r1"))
  assert state["marked"] == [("render", "r1", "expired", "admin_purge")]


def test_purge_user_renders_targets_one_user_and_rejects_unknown_ones(api, monkeypatch):
  state, client = api
  monkeypatch.setattr(quota, "get_user", lambda uid: _async({"id": uid} if uid == "u1" else None)())
  _write(paths.render_final_path("r9"), 400)
  seen = {}
  async def find(ttl_days, user_id=None, include_pinned=False, **kw):
    seen.update(ttl=ttl_days, user=user_id, include_pinned=include_pinned)
    return [{"id": "r9"}]
  monkeypatch.setattr(retention, "find_expired_renders", find)
  monkeypatch.setattr(retention, "find_expired_jobs", _async([]))
  assert client.post("/admin/storage/purge/user-renders", json={"user_id": "ghost"}).status_code == 404
  body = client.post("/admin/storage/purge/user-renders", json={"user_id": "u1", "dry_run": False}).json()
  assert seen == {"ttl": 0, "user": "u1", "include_pinned": False} and body["freed_bytes"] == 400
  assert state["marked"] == [("render", "r9", "deleted", "admin_purge")]
  assert state["audit"][0][1]["scope"] == {"user_id": "u1", "include_pinned": False}
  client.post("/admin/storage/purge/user-renders", json={"user_id": "u1", "include_pinned": True})
  assert seen["include_pinned"] is True            # pinned videos are only purged on explicit request


def test_purge_orphans_ignores_the_grace_period(api, monkeypatch):
  state, client = api
  _write(paths.proxy_path("ghost"), 250)
  async def fetch_all(query, params=()):
    return []
  monkeypatch.setattr(retention, "fetch_all", fetch_all)
  assert client.post("/admin/storage/purge/orphans", json={}).json()["freed_bytes"] == 250     # simulation: a brand-new ghost included
  assert os.path.exists(paths.proxy_path("ghost"))
  client.post("/admin/storage/purge/orphans", json={"dry_run": False})
  assert not os.path.exists(paths.source_dir("ghost"))


def test_a_deletion_failure_is_reported_and_never_marks_the_row(api, sources, monkeypatch):
  state, client = api
  def refuse(path, reason):
    raise OSError("read-only")
  monkeypatch.setattr(fsops, "delete_path", refuse)
  body = client.post("/admin/storage/purge/proxies", json={"dry_run": False}).json()
  assert body["count"] == 0 and len(body["failures"]) == 2 and state["marked"] == []


def test_the_purge_journal_lists_real_purges(api, monkeypatch):
  state, client = api
  from datetime import datetime, timezone
  entries = [
    {"setting_key": "storage_purge:proxies", "changed_by": "a1", "changed_at": datetime(2026, 11, 19, tzinfo=timezone.utc),
     "after_value": {"freed_bytes": 42, "count": 1, "scope": {}, "failures": []}},
    {"setting_key": "gemini_model", "changed_by": "a1", "changed_at": datetime(2026, 11, 19, tzinfo=timezone.utc), "after_value": "x"},
  ]
  monkeypatch.setattr(admin_settings, "get_audit_log", lambda key, limit: _async(entries)())
  body = client.get("/admin/storage/purges").json()
  assert len(body) == 1 and body[0]["kind"] == "proxies" and body[0]["freed_bytes"] == 42 and body[0]["by"] == "a1"


# ── Statistiques ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_stats_break_down_the_volume_by_category(monkeypatch):
  _write(paths.proxy_path("s1"), 1000)
  _write(paths.audio_path("s1"), 100)
  _write(paths.lowres_path("s1"), 50)
  _write(os.path.join(paths.thumbnails_dir("s1"), "c.jpg"), 10)
  _write(os.path.join(paths.source_dir("s1"), "raw.mp4"), 7000)
  _write(paths.render_final_path("r1"), 4000)
  _write(paths.render_thumbnail_path("r1"), 20)
  _write(os.path.join(paths.tmp_dir("t1"), "clips", "c.mp4"), 300)
  _write(paths.job_final_path("u1", "j1"), 900)
  _write(os.path.join(paths.base(), "cookies.txt"), 3)
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr(reservations, "reserved_bytes", _async(2 * GB))

  async def fetch_all(query, params=()):
    if "orphee_storage_reservations" in query:
      return [{"kind": "montage_render", "tasks": 2, "bytes": 2 * GB}]
    if "FROM orphee_clipper_sources s JOIN" in query:
      return [{"id": "s1", "title": "Ma source", "user_id": "u1", "username": "alice"}]
    if "FROM orphee_clipper_sources" in query:
      return [{"id": "s1", "user_id": "u1"}]
    if "FROM orphee_montage_renders" in query:
      return [{"id": "r1", "user_id": "u1"}]
    if "orphee_users" in query:
      return [{"id": "u1", "username": "alice"}]
    return []
  monkeypatch.setattr(stats, "fetch_all", fetch_all)
  monkeypatch.setattr(reservations, "fetch_one", _async({"total": 2 * GB}))

  from app.storage.settings import load_policy
  data = await stats.collect(await load_policy())

  categories = data["by_category_bytes"]
  assert (categories["proxies_720p"], categories["audio"], categories["lowres_360p"], categories["thumbnails"]) == (1000, 100, 50, 10)
  assert categories["sources_other"] == 7000                     # the obsolete raw 1080p is visible, hence purgeable
  assert (categories["renders"], categories["render_thumbnails"], categories["intermediates_and_tmp"]) == (4000, 20, 300)
  assert categories["jobs_legacy"] == 900 and categories["other"] == 3
  assert data["reservations"]["total_bytes"] == 2 * GB and data["reservations"]["by_kind"][0]["tasks"] == 2
  assert data["top_users"][0]["username"] == "alice" and data["top_users"][0]["total_bytes"] == 8160 + 4020
  assert data["top_sources"][0] == {"source_id": "s1", "bytes": 8160, "title": "Ma source", "user_id": "u1", "username": "alice"}
  assert data["disk"]["total_bytes"] > 0 and data["thresholds"]["block_percent"] == 85


# ── Limites par utilisateur ─────────────────────────────────────────────────

def test_set_user_limits_is_audited(api, monkeypatch):
  state, client = api
  seen = {}
  async def set_limits(user_id, quota_gb, daily, reset_quota, reset_daily):
    seen.update(user=user_id, quota=quota_gb, daily=daily, reset_quota=reset_quota, reset_daily=reset_daily)
    return {"id": user_id, "username": "bob", "storage_quota_bytes": 5 * GB, "render_daily_limit": 7}
  monkeypatch.setattr(quota, "set_user_limits", set_limits)
  body = client.put("/admin/storage/users/u9/limits", json={"storage_quota_gb": 5, "render_daily_limit": 7}).json()
  assert seen == {"user": "u9", "quota": 5, "daily": 7, "reset_quota": False, "reset_daily": False}
  assert body["storage_quota_gb"] == 5 and body["render_daily_limit"] == 7
  assert state["audit"][0][0] == "storage_user_limits:u9"


def test_set_user_limits_unknown_user_and_invalid_values(api, monkeypatch):
  state, client = api
  monkeypatch.setattr(quota, "set_user_limits", _async(None))
  assert client.put("/admin/storage/users/ghost/limits", json={"storage_quota_gb": 1}).status_code == 404
  assert client.put("/admin/storage/users/u9/limits", json={"storage_quota_gb": -1}).status_code == 422
  assert client.put("/admin/storage/users/u9/limits", json={"render_daily_limit": -3}).status_code == 422


@pytest.mark.asyncio
async def test_deleting_a_user_deletes_their_files_first(monkeypatch):
  _write(paths.proxy_path("s1"), 100)
  _write(paths.render_final_path("r1"), 200)
  _write(paths.proxy_path("other"), 50)
  async def fetch_all(query, params=()):
    return [{"id": "s1"}] if "clipper_sources" in query else [{"id": "r1"}]
  monkeypatch.setattr(stats, "fetch_all", fetch_all)
  monkeypatch.setattr(fsops, "_log", lambda m: None)
  assert await stats.delete_user_files("u1") == 300
  assert not os.path.exists(paths.source_dir("s1")) and not os.path.exists(paths.render_dir("r1"))
  assert os.path.exists(paths.proxy_path("other"))                  # never another user's files
