"""Deep links (deeplinks.py) and the emails that carry them: analysis done, batch done, expiry, eviction,
video ready. The front's base URL is the APP_URL configuration variable."""
import pytest
import resend

from app import config, deeplinks
from app.services import email
from patching import patch_package


def test_every_front_route_is_built_from_the_configured_base_url(monkeypatch):
  assert deeplinks.studio_url("p1") == "https://vexia.studio/studio/p1"
  assert deeplinks.studio_url("p1", "selection") == "https://vexia.studio/studio/p1?step=selection"
  assert deeplinks.video_url("v1") == "https://vexia.studio/library/v1"
  assert deeplinks.my_videos_url() == "https://vexia.studio/library"
  assert deeplinks.preferences_url() == "https://vexia.studio/me?tab=preferences"
  assert deeplinks.admin_url("costs") == "https://vexia.studio/admin/costs"
  assert deeplinks.share_url("tok") == "https://vexia.studio/v/tok"
  monkeypatch.setattr(config, "APP_URL", "https://front.example/")           # the base is a variable; a trailing slash is not doubled
  assert deeplinks.share_url("tok") == "https://front.example/v/tok" and deeplinks.home_url() == "https://front.example"
  assert deeplinks.studio_url("p1", "done") == "https://front.example/studio/p1?step=done"


def test_an_unknown_project_step_is_refused():
  for step in deeplinks.STEPS:
    deeplinks.studio_url("p1", step)
  with pytest.raises(ValueError):
    deeplinks.studio_url("p1", "nope")


@pytest.fixture
def outbox(monkeypatch):
  sent = []

  async def user_email(user_id):
    return "me@example.invalid"
  patch_package(monkeypatch, email, "RESEND_API_KEY", "key")
  patch_package(monkeypatch, email, "_get_user_email", user_email)
  monkeypatch.setattr(resend.Emails, "send", lambda payload: sent.append(payload))
  return sent


@pytest.mark.asyncio
async def test_the_analysis_mail_reopens_the_project_at_the_selection_step(outbox):
  moments = [{"display_title": "Clutch", "display_description": "Un 1v4"}]
  await email.send_clipper_moments_ready("u1", "s1", "Mon stream", moments, "p1")
  await email.send_clipper_moments_ready("u1", "s2", "Sans projet", moments)
  with_project, without = (m["html"] for m in outbox)
  assert 'href="https://vexia.studio/studio/p1?step=selection"' in with_project
  assert 'href="https://vexia.studio"' in without and "/studio/" not in without


@pytest.mark.asyncio
async def test_the_failed_analysis_mail_reopens_the_project_at_the_source_step(outbox):
  await email.send_clipper_analysis_failed("u1", "s1", "Mon stream", "boom", "p1")
  await email.send_clipper_analysis_failed("u1", "s2", "Sans projet", "boom")
  assert "https://vexia.studio/studio/p1?step=source" in outbox[0]["html"] and "/studio/" not in outbox[1]["html"]


def test_the_batch_mail_links_each_video_in_my_videos_and_the_project_and_carries_no_signed_download_link():
  renders = [
    {"id": "r1", "status": "done", "title": "Clip 1", "duration_seconds": 30},
    {"id": "r2", "status": "failed", "title": "Clip 2", "error": "boom", "error_action": "Relance."},
  ]
  html = email.montage_batch_mail("Lot", renders, "p1").html
  assert 'href="https://vexia.studio/library/r1"' in html and "https://vexia.studio/studio/p1?step=done" in html
  assert "token=" not in html and "/file" not in html and "48 h" not in html                 # no more 48-hour signed link, which could not be revoked
  assert "/studio/" not in email.montage_batch_mail("Lot", renders).html                     # without a project: no project link


def test_the_expiry_and_eviction_mails_point_to_my_videos_and_suggest_pinning():
  from datetime import datetime, timezone
  expiry = email.expiry_notice_mail([{"id": "r1", "title": "Clip", "expires_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}], 2).html
  assert "https://vexia.studio/library/r1" in expiry and "épingle" in expiry.lower()
  assert 'href="https://vexia.studio/library"' in email.eviction_mail(2).html


@pytest.mark.asyncio
async def test_the_video_ready_mail_links_to_the_video_in_my_videos(outbox):
  await email.send_video_ready("u1", "job-1", "Ma vidéo", 90, file_size=1024)
  html = outbox[0]["html"]
  assert 'href="https://vexia.studio/library/job-1"' in html and "{{" not in html and "token=" not in html


def test_the_old_stateless_share_helpers_are_gone():
  for name in ("create_download_token", "verify_download_token", "build_share_link", "build_montage_file_link"):
    assert not hasattr(email, name), name
