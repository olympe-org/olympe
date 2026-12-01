"""Downloads are kept 48 h, renders (clips and montages) 30 days: two settings. Real PostgreSQL
(see conftest.db_user); files live under tmp_path. Only this test's own rows are ever purged."""
import os
from datetime import datetime, timedelta, timezone

import pytest
import resend

from app import admin_settings, media_tokens
from app.main import app
from app.routers.admin import require_admin
from app.services import email
from app.storage import cleaner, paths, retention, settings
from app.storage.settings import ACTIVATION_KEY, DownloadRetention, load_policy

from conftest import db_execute
from test_videos_api import _job, _render
from patching import patch_package

pytestmark = pytest.mark.asyncio

LONG_AGO = datetime(2000, 1, 1, tzinfo=timezone.utc)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


def _now():
  return datetime.now(timezone.utc)


def _date(value):
  return None if value is None else datetime.fromisoformat(value)


def _close(a, b, seconds=120):
  return a is not None and abs((a - b).total_seconds()) < seconds


@pytest.fixture
def configure(monkeypatch):
  """Admin settings and the activation of the rule, without writing any global setting."""
  values: dict = {}
  real = admin_settings.get_effective

  async def effective(key, fallback, as_of=None):
    if key in values:
      return values[key]
    if key.startswith("storage_"):
      return fallback
    return await real(key, fallback, as_of)

  monkeypatch.setattr(admin_settings, "get_effective", effective)

  def set_(since=LONG_AGO, previous=30.0, **overrides):
    values.clear()
    values[ACTIVATION_KEY] = {"since": since.isoformat(), "previous_ttl_days": previous}
    values.update(overrides)

  set_()
  return set_


@pytest.fixture
def client(api, db_user, monkeypatch):
  async def token_user(token):
    return db_user

  monkeypatch.setattr(media_tokens, "load_token_user", token_user)
  return api


async def _expired_jobs(user):
  policy = await load_policy()
  return {str(r["id"]) for r in await retention.find_expired_jobs(policy.downloads, user_id=str(user["id"]))}


async def _expired_renders(user):
  policy = await load_policy()
  return {str(r["id"]) for r in await retention.find_expired_renders(policy.render_ttl_days, user_id=str(user["id"]))}


def _videos(client):
  return {v["id"]: v for v in client.get("/videos").json()["items"]}


# ── The two durations ────────────────────────────────────────────────────────

async def test_a_download_older_than_48_hours_expires_while_a_render_of_the_same_age_stays(configure, db_user):
  old, fresh = await _job(db_user, finished=_now() - 49 * HOUR), await _job(db_user, finished=_now() - 47 * HOUR)
  await _render(db_user, finished=_now() - 49 * HOUR)
  assert await _expired_jobs(db_user) == {old}
  assert await _expired_renders(db_user) == set()

  policy = await load_policy()
  rows = await retention.find_expired_jobs(policy.downloads, user_id=str(db_user["id"]))
  await retention.purge_job_files(rows, retention.REASON_EXPIRED, "expired")
  assert not os.path.exists(paths.job_final_path(db_user["id"], old))
  assert os.path.exists(paths.job_final_path(db_user["id"], fresh))


async def test_a_pinned_download_stays_and_one_being_read_is_not_removed(configure, db_user):
  await _job(db_user, pinned=True, finished=_now() - 10 * DAY)
  reading = await _job(db_user, finished=_now() - 10 * DAY)
  await retention.touch_job_download(reading)
  assert await _expired_jobs(db_user) == set()
  await db_execute("UPDATE orphee_jobs SET last_downloaded_at = now() - interval '16 minutes' WHERE id = %s", (reading,))
  assert await _expired_jobs(db_user) == {reading}


async def test_the_library_shows_each_kind_with_its_own_deadline(configure, client, db_user):
  finished = _now() - 5 * HOUR
  job, render = await _job(db_user, finished=finished), await _render(db_user, finished=finished)
  pinned = await _job(db_user, pinned=True, finished=finished)
  videos = _videos(client)
  assert _close(_date(videos[job]["expires_at"]), finished + 2 * DAY, 1)
  assert _close(_date(videos[render]["expires_at"]), finished + 30 * DAY, 1)
  assert videos[pinned]["expires_at"] is None
  assert _close(_date(client.get(f"/videos/{job}").json()["expires_at"]), finished + 2 * DAY, 1)
  ordered = [v["id"] for v in client.get("/videos?sort=expires_at&order=asc").json()["items"]]
  assert ordered == [job, render, pinned]


async def test_projects_and_the_admin_views_of_an_account_use_the_download_duration(configure, client, db_user):
  project = client.post("/projects", json={"type": "download"}).json()["id"]
  finished = _now() - 5 * HOUR
  job = await _job(db_user, finished=finished, project_id=project)
  detail = client.get(f"/projects/{project}").json()
  assert [_date(v["expires_at"]) for v in detail["videos"]] == [_date(_videos(client)[job]["expires_at"])]
  app.dependency_overrides[require_admin] = lambda: {**db_user, "is_admin": True}
  base = f"/admin/users/{db_user['id']}/videos"
  try:
    listed = client.get(base).json()["items"][0]
    one = client.get(f"{base}/{job}").json()
  finally:
    await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (db_user["id"],))
  for item in (listed, one):
    assert _close(_date(item["expires_at"]), finished + 2 * DAY, 1)


async def test_changing_one_duration_never_changes_the_other(configure, client, db_user):
  finished = _now() - 5 * HOUR
  job, render = await _job(db_user, finished=finished), await _render(db_user, finished=finished)
  for overrides, download_days, render_days in (
      ({}, 2, 30), ({"storage_download_ttl_days": 5}, 5, 30), ({"storage_render_ttl_days": 7}, 2, 7)):
    configure(**overrides)
    videos = _videos(client)
    assert _close(_date(videos[job]["expires_at"]), finished + download_days * DAY, 1), overrides
    assert _close(_date(videos[render]["expires_at"]), finished + render_days * DAY, 1), overrides
    space = client.get("/montage/storage").json()
    config = client.get("/montage/config").json()["videos"]
    for body in (space, config):
      assert (body["retention_days"], body["download_retention_days"]) == (render_days, download_days), overrides


async def test_the_new_setting_is_listed_validated_and_set_like_the_others(monkeypatch):
  from fastapi import HTTPException
  from app.routers import admin_settings as router
  validator, fallback, active = router._REGISTRY["storage_download_ttl_days"]
  assert fallback == 2 and active is True
  for bad in (0, -1, "2", True):
    with pytest.raises(ValueError):
      validator(bad)
  validator(0.5)
  assert ACTIVATION_KEY not in router._REGISTRY                      # a recorded fact, not a setting
  with pytest.raises(HTTPException):
    router._registry_entry(ACTIVATION_KEY)


# ── Downloads already there when the rule arrives ────────────────────────────

# (finished, activation, expected deadline), all relative to now; former duration: 30 days.
TRANSITION = {
  "old download: keeps its 30 days": (-10 * DAY, -HOUR, 20 * DAY),
  "just finished before the activation: 30 days too": (-2 * HOUR, -HOUR, 30 * DAY - 2 * HOUR),
  "old, more than 48 h after the activation: still there": (-10 * DAY, -3 * DAY, 20 * DAY),
  "already past its former deadline: stays expired": (-31 * DAY, -HOUR, -DAY),
  "finished after the activation: 48 h": (-HOUR, -3 * DAY, -HOUR + 2 * DAY),
  "finished after the activation, over 48 h ago: expired": (-49 * HOUR, -3 * DAY, -HOUR),
}


@pytest.mark.parametrize("case", list(TRANSITION))
async def test_only_downloads_finished_after_the_activation_get_48_hours(case, configure, client, db_user):
  finished_in, since_in, deadline_in = TRANSITION[case]
  now = _now()
  finished, since = now + finished_in, now + since_in
  configure(since=since)
  job = await _job(db_user, finished=finished)
  shown = _date(_videos(client)[job]["expires_at"])
  assert _close(shown, now + deadline_in), case
  assert _close(shown, DownloadRetention(2, since, 30).expires_at(finished), 1)      # same rule in Python and SQL
  assert (job in await _expired_jobs(db_user)) is (deadline_in < timedelta(0)), case


@pytest.mark.parametrize("setting", ["storage_download_ttl_days", "storage_render_ttl_days"])
async def test_no_setting_changed_afterwards_moves_an_older_download(setting, configure, client, db_user):
  finished = _now() - 10 * DAY
  job = await _job(db_user, finished=finished)
  for value in (1, 90):
    configure(since=_now() - HOUR, **{setting: value})
    assert _close(_date(_videos(client)[job]["expires_at"]), finished + 30 * DAY, 1), (setting, value)
    assert await _expired_jobs(db_user) == set()


async def test_the_activation_is_recorded_once_with_the_former_duration(download_activation, monkeypatch):
  """The real recording, on the throwaway database: skipped if this database already has its own."""
  query = "SELECT value, created_by FROM orphee_admin_settings WHERE setting_key = %s"
  try:
    if await db_execute(query, (ACTIVATION_KEY,)):
      pytest.skip("Cette base a déjà sa date de mise en service : on n'y touche pas.")
  except pytest.skip.Exception:
    raise
  except Exception:
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL.")
  monkeypatch.setattr(settings, "record_activation", download_activation)
  admin_settings._cache_invalidate(ACTIVATION_KEY)

  async def effective(key, fallback, as_of=None):
    if key == "storage_render_ttl_days":
      return 12
    if key == ACTIVATION_KEY:
      row = await db_execute(query, (key,))
      return row[0]["value"] if row else fallback
    return fallback

  monkeypatch.setattr(admin_settings, "get_effective", effective)
  try:
    first = (await load_policy()).downloads
    assert first.previous_ttl_days == 12 and _close(first.since, _now())
    again = await download_activation(99)                       # a second process, later
    assert (_date(again["since"]), again["previous_ttl_days"]) == (first.since, 12)
    assert (await load_policy()).downloads == first
    assert len(await db_execute(query, (ACTIVATION_KEY,))) == 1
  finally:
    await db_execute("DELETE FROM orphee_admin_settings WHERE setting_key = %s", (ACTIVATION_KEY,))
    admin_settings._cache_invalidate(ACTIVATION_KEY)


# ── Mails ────────────────────────────────────────────────────────────────────

async def test_no_expiry_notice_for_a_download_while_a_render_is_still_announced(configure, db_user, monkeypatch):
  user = str(db_user["id"])
  await _job(db_user, finished=_now())
  await _job(db_user, finished=_now() - 47 * HOUR)
  render = await _render(db_user, finished=_now() - 29 * DAY)
  real_claim, sent = retention.claim_expiry_notice, []
  mine = {render}

  async def claim_mine(render_id):                   # never mark another test's or account's rows
    return str(render_id) in mine and await real_claim(render_id)

  async def send(user_id, rows):
    if str(user_id) == user:
      sent.append([str(r["id"]) for r in rows])

  patch_package(monkeypatch, retention, "claim_expiry_notice", claim_mine)
  patch_package(monkeypatch, email, "send_render_expiry_notice", send)
  await cleaner.notify_expiring_renders(await load_policy())
  assert sent == [[render]]
  marked = await db_execute("SELECT 1 FROM orphee_jobs WHERE user_id = %s AND expiry_notice_sent_at IS NOT NULL", (user,))
  assert marked == []


async def test_no_download_mail_announces_a_retention_duration(monkeypatch):
  mails = []
  patch_package(monkeypatch, email, "RESEND_API_KEY", "test")

  async def recipient(*args, **kwargs):
    return "quelqu-un@example.invalid"

  patch_package(monkeypatch, email, "_recipient", recipient)
  patch_package(monkeypatch, email, "_get_user_email", recipient)
  monkeypatch.setattr(resend.Emails, "send", lambda params: mails.append(params["subject"] + params["html"]))
  await email.send_video_ready("u", "j", "Ma vidéo", 60, 1000)
  await email.send_video_failed("u", "j", "Ma vidéo", "erreur")
  await email.send_video_cancelled("u", "j", "Ma vidéo")
  await email.send_render_eviction_notice("u", 1)
  assert len(mails) == 4
  for text in mails:
    assert "30 jours" not in text and "retirée du serveur le" not in text


# ── Share links ──────────────────────────────────────────────────────────────

def _link_dates(client, video, token):
  """Every place that announces the link's end: creation is checked by the caller."""
  return [_date(client.get(f"/videos/{video}/share").json()["share"]["expires_at"]),
          _date(_videos(client)[video]["share"]["expires_at"]),
          _date(client.get(f"/shared/{token}").json()["link_expires_at"])]


@pytest.mark.parametrize("duration", ["24h", "48h", "7d", "until_file_expires"])
async def test_a_share_link_never_announces_a_date_after_the_files(duration, configure, client, db_user):
  finished = _now() - 5 * HOUR
  job = await _job(db_user, finished=finished)
  created = client.post(f"/videos/{job}/share", json={"duration": duration}).json()
  expected = _now() + DAY if duration == "24h" else finished + 2 * DAY          # the file ends in 43 h
  for shown in [_date(created["expires_at"]), *_link_dates(client, job, created["token"])]:
    assert _close(shown, expected), (duration, shown)


async def test_a_pinned_download_does_not_cap_its_link_and_a_render_keeps_its_own(configure, client, db_user):
  job, render = await _job(db_user, finished=_now() - HOUR), await _render(db_user, finished=_now() - HOUR)
  assert client.put(f"/videos/{job}/pin").status_code == 200
  for video in (job, render):
    token = client.post(f"/videos/{video}/share", json={"duration": "7d"}).json()["token"]
    for shown in _link_dates(client, video, token):
      assert _close(shown, _now() + 7 * DAY)
  token = client.post(f"/videos/{job}/share", json={"duration": "until_file_expires"}).json()["token"]
  assert _link_dates(client, job, token) == [None, None, None]


async def test_once_the_file_is_gone_the_link_does_not_announce_a_later_date(configure, client, db_user):
  job = await _job(db_user, finished=_now() - HOUR)
  client.post(f"/videos/{job}/share", json={"duration": "7d"})
  await retention.mark_job_file_deleted(job, "expired", retention.REASON_EXPIRED)
  assert _close(_date(client.get(f"/videos/{job}/share").json()["share"]["expires_at"]), _now())


# ── Admin purge ──────────────────────────────────────────────────────────────

async def test_the_admin_purge_of_expired_files_applies_each_duration(configure, client, db_user):
  job = await _job(db_user, finished=_now() - 49 * HOUR)
  recent = await _job(db_user, finished=_now() - 47 * HOUR)
  render = await _render(db_user, finished=_now() - 49 * HOUR)
  app.dependency_overrides[require_admin] = lambda: {**db_user, "is_admin": True}
  body = client.post("/admin/storage/purge/expired-renders", json={"dry_run": True}).json()
  assert body["scope"] == {"older_than_days": 30, "download_older_than_days": 2}
  listed = {item["id"] for item in body["items"]}
  assert job in listed and recent not in listed and render not in listed
