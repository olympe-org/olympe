"""The periodic cleaner: the chain of rules, a single notice before expiry, and the advisory lock (a single active cleaner)."""
import uuid

import psycopg
import pytest

from app import admin_settings
from app.config import DATABASE_URL
from app.services import email
from app.storage import cleaner, fsops, reservations, retention
from app.storage.settings import load_policy
from patching import patch_package

pytestmark = pytest.mark.asyncio


def _async(value):
  async def f(*a, **kw):
    return value
  return f


async def test_policy_defaults_match_the_specification(monkeypatch):
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  p = await load_policy()
  assert (p.source_files_ttl_hours, p.failed_intermediate_ttl_hours, p.render_ttl_days) == (48, 48, 30)
  assert p.downloads.ttl_days == 2
  assert (p.render_expiry_notice_days, p.orphan_grace_hours) == (2, 24)
  assert (p.purge_threshold_percent, p.block_threshold_percent) == (75, 85)
  assert p.user_quota_bytes == 2 * 1024 ** 3 and p.render_daily_limit == 0


async def test_admin_setting_overrides_the_default(monkeypatch):
  async def effective(key, fallback, as_of=None):
    return 7 if key == "storage_render_ttl_days" else fallback
  monkeypatch.setattr(admin_settings, "get_effective", effective)
  assert (await load_policy()).render_ttl_days == 7.0


@pytest.fixture
def steps(monkeypatch):
  calls = []
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())

  async def sources(ttl, **kw):
    calls.append(("find_sources", ttl))
    return [{"id": "s1"}]

  async def purge_sources(rows, reason, dry_run=False):
    if not rows:
      return retention.PurgeResult(False)
    calls.append(("purge_sources", reason))
    return retention.PurgeResult(False, [retention.PurgeItem("source_files", "s1", "p", 100, reason)])

  patch_package(monkeypatch, retention, "find_purged_with_files", _async([]))

  async def renders(ttl, **kw):
    calls.append(("find_renders", ttl))
    return [{"id": "r1"}]

  async def purge_renders(rows, reason, state="expired", dry_run=False):
    calls.append(("purge_renders", state))
    return retention.PurgeResult(False, [retention.PurgeItem("render", "r1", "f", 900, reason)])

  async def jobs(rule, **kw):
    calls.append(("find_jobs", rule.ttl_days))
    return [{"id": "j1"}]

  async def purge_jobs(rows, reason, state="expired", dry_run=False):
    calls.append(("purge_jobs", state))
    return retention.PurgeResult(False, [retention.PurgeItem("job", "j1", "f", 100, reason)])

  async def tmp(*a, **kw):
    calls.append(("find_tmp", a))
    return [("/t", "x")]

  async def purge_tmp(c, dry_run=False):
    calls.append(("purge_tmp", len(c)))
    return retention.PurgeResult(False)

  async def orphans(*a, **kw):
    calls.append(("find_orphans", a))
    return []

  async def purge_orphans(o, dry_run=False):
    calls.append(("purge_orphans", len(o)))
    return retention.PurgeResult(False)

  for name, fn in (("find_expirable_sources", sources), ("purge_source_files", purge_sources),
                   ("find_expired_renders", renders), ("purge_render_files", purge_renders),
                   ("find_expired_jobs", jobs), ("purge_job_files", purge_jobs),
                   ("find_tmp_candidates", tmp), ("purge_tmp", purge_tmp),
                   ("find_orphans", orphans), ("purge_orphans", purge_orphans)):
    patch_package(monkeypatch, retention, name, fn)
  monkeypatch.setattr(cleaner, "notify_expiring_renders", _async(2))
  monkeypatch.setattr(fsops, "disk_usage", lambda path=None: fsops.DiskUsage(100 * 1024 ** 3, 30 * 1024 ** 3, 70 * 1024 ** 3))
  monkeypatch.setattr(reservations, "current_state", _async(reservations.DiskState(100, 70, 30.0, 0, 70, False)))
  return calls


async def test_a_pass_applies_every_rule_with_the_configured_durations(steps):
  report = await cleaner.run_cleanup()
  assert steps[0] == ("find_sources", 48) and ("find_renders", 30) in steps
  assert ("find_tmp", (48, 24)) in steps and ("find_orphans", (24,)) in steps
  assert ("purge_renders", "expired") in steps
  assert ("find_jobs", 2) in steps and ("purge_jobs", "expired") in steps      # downloads: their own 48 h
  assert report.result.freed_bytes == 1100 and report.notified_renders == 2
  assert "1100" not in report.summary() and "2 vidéo(s) annoncée(s)" in report.summary()


async def test_expiry_notice_is_one_mail_per_user_and_each_video_is_announced_once(monkeypatch):
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
  rows = [{"id": "r1", "user_id": "u1", "title": "A", "expires_at": now}, {"id": "r2", "user_id": "u1", "title": "B", "expires_at": now},
          {"id": "r3", "user_id": "u2", "title": "C", "expires_at": now}]
  claimed = set()

  async def claim(render_id):
    if render_id in claimed:
      return False
    claimed.add(render_id)
    return True
  sent = []
  patch_package(monkeypatch, retention, "find_renders_to_notify", _async(rows))
  patch_package(monkeypatch, retention, "claim_expiry_notice", claim)
  patch_package(monkeypatch, email, "send_render_expiry_notice", lambda uid, renders: sent.append((uid, [r["id"] for r in renders])) or _async(None)())

  policy = await load_policy()
  assert await cleaner.notify_expiring_renders(policy) == 3
  assert sent == [("u1", ["r1", "r2"]), ("u2", ["r3"])]
  assert await cleaner.notify_expiring_renders(policy) == 0 and len(sent) == 2      # nothing sent again on the next pass


async def test_a_failing_mail_never_stops_the_cleanup(monkeypatch):
  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  patch_package(monkeypatch, retention, "find_renders_to_notify", _async([{"id": "r1", "user_id": "u1", "title": "A", "expires_at": None}]))
  patch_package(monkeypatch, retention, "claim_expiry_notice", _async(True))
  async def boom(*a):
    raise RuntimeError("resend down")
  patch_package(monkeypatch, email, "send_render_expiry_notice", boom)
  assert await cleaner.notify_expiring_renders(await load_policy()) == 1


async def test_notice_can_be_disabled(monkeypatch):
  async def effective(key, fallback, as_of=None):
    return 0 if key == "storage_render_expiry_notice_days" else fallback
  monkeypatch.setattr(admin_settings, "get_effective", effective)
  patch_package(monkeypatch, retention, "find_renders_to_notify", lambda *a: pytest.fail("ne doit pas chercher"))
  assert await cleaner.notify_expiring_renders(await load_policy()) == 0


def test_expiry_email_is_in_french_and_lists_each_video():
  from datetime import datetime, timezone
  html = email.render_expiry_notice_email_html([{"id": "vid-1", "title": "Super clip", "expires_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}])
  assert "Super clip" in html and "01/12/2026" in html and "régénérer" in html.lower()
  assert "https://vexia.studio/videos/vid-1" in html and "épingle" in html.lower()   # deep link plus an invitation to pin


async def test_only_one_cleaner_runs_at_a_time(monkeypatch):
  try:
    holder = await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True, connect_timeout=2)
  except Exception:
    pytest.skip("Pas de PostgreSQL réel joignable.")
  key = 900_000_000 + uuid.uuid4().int % 1_000_000          # a test key: never the real cleaner's
  monkeypatch.setattr(cleaner, "CLEANER_LOCK_KEY", key)
  ran = []
  async def fake_cleanup():
    ran.append(1)
    return "report"
  monkeypatch.setattr(cleaner, "run_cleanup", fake_cleanup)
  async with holder:
    await holder.execute("SELECT pg_advisory_lock(%s)", (key,))
    assert await cleaner.run_cleanup_locked() is None and ran == []          # another cleaner is working
    await holder.execute("SELECT pg_advisory_unlock(%s)", (key,))
    assert await cleaner.run_cleanup_locked() == "report" and ran == [1]
    assert await cleaner.run_cleanup_locked() == "report"                   # the lock was released
