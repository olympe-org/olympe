"""Unified "My videos", pinning, share links v2 and a link's public page, on a real PostgreSQL database
(see conftest.db_user). Files live under tmp_path."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import admin_settings, media_tokens
from app.auth import require_auth
from app.main import app
from app.storage.settings import DownloadRetention
from app.storage import paths, retention
from app.videos import shares, store

from conftest import db_execute

pytestmark = pytest.mark.asyncio

VIDEO_BYTES = b"0123456789"


@pytest.fixture
def api(api, db_user, monkeypatch):
  """The shared signed-in client, whose signed media URLs resolve to the same user."""
  monkeypatch.setattr(media_tokens, "load_token_user", lambda token: _user(db_user))
  return api


async def _user(user):
  return user


def _ago(days=0.0, hours=0.0):
  return datetime.now(timezone.utc) - timedelta(days=days, hours=hours)


async def _render(user, title="Un clip", file_state="available", with_file=True, finished=None, size=1000, pinned=False,
                  project_id=None, duration=30.0, **extra):
  batch = (await db_execute("INSERT INTO orphee_montage_batches (user_id, title) VALUES (%s, 'Lot') RETURNING id", (user["id"],)))[0]["id"]
  scene = (await db_execute("INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) VALUES (%s, gen_random_uuid(), 1, '{}') RETURNING id",
                            (user["id"],)))[0]["id"]
  render_id = str((await db_execute(
    "INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status, title, file_state, finished_at, file_size_bytes, width, height, "
    "duration_seconds, project_id, pinned_at, language, description, hashtags, credits, created_at) "
    "VALUES (%s, %s, %s, 'done', %s, %s, %s, %s, 1080, 1920, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
    (user["id"], batch, scene, title, file_state, finished or _ago(1), size, duration, project_id, _ago() if pinned else None,
     extra.get("language", "fr"), extra.get("description", "Une description"), extra.get("hashtags", ["valorant", "#clutch"]),
     extra.get("credits", '[{"channel": "Zerator", "url": "https://youtu.be/x?t=3s"}]'), extra.get("created") or finished or _ago(1))))[0]["id"])
  directory = paths.render_dir(render_id)
  os.makedirs(directory)
  with open(paths.render_thumbnail_path(render_id), "wb") as f:
    f.write(b"jpg")
  if with_file:
    with open(paths.render_final_path(render_id), "wb") as f:
      f.write(VIDEO_BYTES)
    await db_execute("UPDATE orphee_montage_renders SET output_path = %s, thumbnail_path = %s WHERE id = %s",
                     (paths.render_final_path(render_id), paths.render_thumbnail_path(render_id), render_id))
  else:
    await db_execute("UPDATE orphee_montage_renders SET thumbnail_path = %s WHERE id = %s", (paths.render_thumbnail_path(render_id), render_id))
  return render_id


async def _job(user, title="Un téléchargement", file_state="available", with_file=True, finished=None, size=2000, pinned=False,
               project_id=None, status="done", thumbnail="https://img.example/t.jpg", duration=60):
  job_id = str((await db_execute(
    "INSERT INTO orphee_jobs (user_id, title, status, file_state, finished_at, file_size_bytes, duration_seconds, project_id, pinned_at, "
    "thumbnail_url, source_url, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'https://youtu.be/x', %s) RETURNING id",
    (user["id"], title, status, file_state, finished or _ago(2), size, duration, project_id, _ago() if pinned else None, thumbnail,
     finished or _ago(2))))[0]["id"])
  if with_file:
    os.makedirs(os.path.dirname(paths.job_final_path(user["id"], job_id)))
    with open(paths.job_final_path(user["id"], job_id), "wb") as f:
      f.write(VIDEO_BYTES)
  return job_id


# ── Unified list ─────────────────────────────────────────────────────────────

async def test_one_list_mixes_renders_and_downloads_with_their_status_and_expiry(api, db_user):
  render = await _render(db_user, finished=_ago(1))
  job = await _job(db_user, finished=_ago(3))
  await _job(db_user, status="downloading")                                  # not finished: absent
  other = (await db_execute("INSERT INTO orphee_users (username, password_hash) VALUES (%s, 'x') RETURNING *", (f"o-{uuid.uuid4().hex[:8]}",)))[0]
  try:
    await _render(other)                                                      # another account's: absent
    body = api.get("/videos").json()
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (other["id"],))
  assert body["total"] == 2 and [(v["kind"], v["id"]) for v in body["items"]] == [("render", render), ("download", job)]
  clip, download = body["items"]
  assert (clip["status"], clip["status_label"], clip["can_regenerate"], clip["pinned"]) == ("ready", None, False, False)
  assert clip["file_url"] == f"/montage/videos/{render}/file" and download["file_url"] == f"/jobs/{job}/download"
  assert (clip["width"], clip["height"], clip["duration_seconds"], clip["file_size_bytes"]) == (1080, 1920, 30.0, 1000)
  expires = datetime.fromisoformat(clip["expires_at"]) - datetime.fromisoformat(clip["finished_at"])
  assert expires.days == 30                                                    # finished_at + retention (30 days)
  assert clip["link"] == f"https://vexia.studio/library/{render}" and clip["project_id"] is None and clip["share"] is None
  assert body["media_expires_at"]


async def test_thumbnails_are_signed_for_renders_and_remote_for_downloads(api, db_user):
  render = await _render(db_user)
  job = await _job(db_user, thumbnail="https://img.example/dl.jpg")
  bare = await _job(db_user, thumbnail=None)
  items = {v["id"]: v for v in api.get("/videos").json()["items"]}
  signed = items[render]["thumbnail_url"]
  assert signed.startswith(f"/montage/videos/{render}/thumbnail?token=")
  assert api.get(signed).status_code == 200                                    # directly usable in <img>, no header
  assert items[job]["thumbnail_url"] == "https://img.example/dl.jpg" and items[bare]["thumbnail_url"] is None
  token = signed.split("token=")[1]
  assert api.get(f"/montage/videos/{render}/file?token={token}").status_code == 403       # the thumbnail token does not read the video


@pytest.mark.parametrize("state,label", [("expired", "expirée"), ("evicted", "retirée du serveur"), ("deleted", "supprimée")])
async def test_an_unavailable_video_stays_listed_with_its_status_and_a_regenerate_action(api, db_user, state, label):
  render = await _render(db_user, file_state=state, with_file=False)
  item = api.get("/videos").json()["items"][0]
  assert (item["status"], item["status_label"], item["can_regenerate"]) == (state, label, True)
  assert item["file_url"] is None and item["expires_at"] is None and item["regenerate_url"] == f"/videos/{render}/regenerate"
  assert api.get(item["thumbnail_url"]).status_code == 200                      # the thumbnail survives


async def test_the_publication_texts_are_ready_to_copy_in_the_publication_language(api, db_user):
  await _render(db_user, language="en", description="He clutched it.", hashtags=["valorant", "#clutch"],
                credits='[{"channel": "Zerator", "url": "https://youtu.be/x?t=3s"}]')
  await _render(db_user, language="fr", title="Titre FR", description="Un clutch.", hashtags=[],
                credits='[{"channel": "Zerator", "url": "https://youtu.be/x"}, {"channel": null, "url": "https://youtu.be/y"}]', created=_ago(0.1))
  fr, en = api.get("/videos?sort=created_at").json()["items"]
  assert en["publication"] == {
    "language": "en", "title": "Un clip", "description": "He clutched it.", "hashtags": ["#valorant", "#clutch"],
    "description_with_hashtags": "He clutched it.\n\n#valorant #clutch\n\nSource: Zerator — https://youtu.be/x?t=3s",   # credits LAST
    "credits": [{"channel": "Zerator", "url": "https://youtu.be/x?t=3s"}], "credits_text": "Source: Zerator — https://youtu.be/x?t=3s",
    "length": 77, "limits": {"max_description_length": 2200, "min_hashtags": 3, "max_hashtags": 8, "max_title_length": 100}}
  assert fr["publication"]["credits_text"] == "Source : Zerator — https://youtu.be/x\nSource : https://youtu.be/y"
  assert fr["publication"]["description_with_hashtags"] == (                                     # no hashtags: no empty block
    "Un clutch.\n\nSource : Zerator — https://youtu.be/x\nSource : https://youtu.be/y")
  download = await _job(db_user)
  assert {v["id"]: v for v in api.get("/videos").json()["items"]}[download]["publication"] is None


async def test_filters_and_sorting(api, db_user):
  project = str(uuid.uuid4())
  await db_execute("INSERT INTO orphee_projects (id, user_id, type) VALUES (%s, %s, 'montage')", (project, db_user["id"]))
  alpha = await _render(db_user, "Alpha", size=300, duration=10.0, project_id=project, finished=_ago(5))
  beta = await _job(db_user, "Beta clip", size=100, duration=90, finished=_ago(3), pinned=True)
  gamma = await _render(db_user, "gamma 100%", size=200, duration=50.0, file_state="expired", with_file=False, finished=_ago(1))

  def ids(query):
    return [v["id"] for v in api.get(f"/videos?{query}").json()["items"]]
  assert ids("kind=download") == [beta] and set(ids("kind=render")) == {alpha, gamma}
  assert ids("status=expired") == [gamma] and set(ids("status=ready")) == {alpha, beta}
  assert ids("pinned=true") == [beta] and set(ids("pinned=false")) == {alpha, gamma}
  assert ids(f"project_id={project}") == [alpha]
  assert ids("q=BETA") == [beta] and ids("q=100%25") == [gamma] and len(ids("q=%25")) == 1       # case-insensitive search, literal %
  assert ids("sort=size&order=asc") == [beta, gamma, alpha] and ids("sort=duration") == [beta, gamma, alpha]
  assert ids("sort=title&order=asc") == [alpha, beta, gamma]
  by_expiry = ids("sort=expires_at&order=asc")
  assert by_expiry[0] == alpha and set(by_expiry[1:]) == {beta, gamma}                                  # without a deadline (pinned, expired) at the end
  assert ids("sort=expires_at&order=desc")[0] == alpha
  assert ids("created_after=" + (_ago(2)).strftime("%Y-%m-%dT%H:%M:%SZ")) == [gamma]
  page = api.get("/videos?limit=1&offset=1&sort=created_at&order=asc").json()
  assert page["total"] == 3 and [v["id"] for v in page["items"]] == [beta]
  for bad in ("kind=nope", "status=nope", "sort=nope", "order=up", "project_id=x", "limit=0"):
    assert api.get(f"/videos?{bad}").status_code == 422, bad


async def test_a_pinned_video_has_no_expiry_date(api, db_user):
  await _render(db_user, pinned=True)
  item = api.get("/videos").json()["items"][0]
  assert item["pinned"] is True and item["expires_at"] is None and item["status"] == "ready"


async def test_the_list_only_holds_the_callers_videos_even_for_an_admin(api, db_user):
  await _render(db_user)
  assert api.get("/videos?user_id=" + str(uuid.uuid4())).json()["detail"]["code"] == "USER_ID_NOT_ALLOWED"
  admin = {**db_user, "id": uuid.uuid4(), "is_admin": True}            # another account, administrator
  app.dependency_overrides[require_auth] = lambda: admin
  listing = api.get("/videos").json()
  assert (listing["total"], listing["items"]) == (0, [])
  assert api.get(f"/videos?user_id={db_user['id']}").status_code == 400


async def test_the_video_detail_carries_the_render_and_is_private(api, db_user):
  render, job = await _render(db_user), await _job(db_user)
  detail = api.get(f"/videos/{render}").json()
  assert detail["id"] == render and detail["render"]["id"] == render and detail["render"]["status"] == "done"
  assert "render" not in api.get(f"/videos/{job}").json()
  assert api.get(f"/videos/{uuid.uuid4()}").status_code == 404 and api.get("/videos/pas-un-uuid").status_code == 404
  other = {**db_user, "id": uuid.uuid4(), "is_admin": False}
  app.dependency_overrides[require_auth] = lambda: other
  assert api.get(f"/videos/{render}").status_code == 404


async def test_no_cost_or_token_in_the_lists(api, db_user):
  await _render(db_user)
  await _job(db_user)
  dumped = str(api.get("/videos").json()).lower()
  assert "cost" not in dumped and "price" not in dumped and "tokens" not in dumped


@pytest.fixture
def pin_limit(monkeypatch):
  def set_limit(limit):
    async def get_effective(key, fallback, as_of=None):
      return limit if key == "storage_max_pinned_videos" else fallback
    monkeypatch.setattr(admin_settings, "get_effective", get_effective)
  return set_limit


async def test_pinning_is_idempotent_counts_toward_the_maximum_and_unpinning_frees_a_place(api, db_user, pin_limit):
  pin_limit(2)
  a, b, c = await _render(db_user), await _job(db_user), await _render(db_user)
  assert api.put(f"/videos/{a}/pin").json() == {"id": a, "pinned": True, "pinned_count": 1, "pinned_max": 2}
  assert api.put(f"/videos/{a}/pin").json()["pinned_count"] == 1
  assert api.put(f"/videos/{b}/pin").json()["pinned_count"] == 2                             # renders AND downloads
  refused = api.put(f"/videos/{c}/pin")
  detail = refused.json()["detail"]
  assert refused.status_code == 409 and detail["code"] == "PIN_LIMIT_REACHED" and (detail["limit"], detail["used"]) == (2, 2)
  assert api.delete(f"/videos/{a}/pin").json() == {"id": a, "pinned": False, "pinned_count": 1, "pinned_max": 2}
  assert api.delete(f"/videos/{a}/pin").json()["pinned"] is False                           # idempotent
  assert api.put(f"/videos/{c}/pin").status_code == 200


async def test_the_pin_limit_can_be_zero_to_disable_pinning(api, db_user, pin_limit):
  pin_limit(0)
  assert api.put(f"/videos/{await _render(db_user)}/pin").status_code == 409


async def test_simultaneous_pins_never_exceed_the_maximum(db_user):
  ids = [await _render(db_user) for _ in range(6)]
  results = await asyncio.gather(*(store.set_pinned(str(db_user["id"]), "render", i, True, 3) for i in ids), return_exceptions=True)
  assert sum(1 for r in results if r is True) == 3 and sum(1 for r in results if isinstance(r, store.PinLimitReached)) == 3
  assert await store.count_pinned(str(db_user["id"])) == 3


async def test_only_a_ready_video_of_mine_can_be_pinned(api, db_user):
  gone = await _render(db_user, file_state="expired", with_file=False)
  response = api.put(f"/videos/{gone}/pin")
  assert response.status_code == 409 and response.json()["detail"]["code"] == "VIDEO_NOT_READY"
  other = {**db_user, "id": uuid.uuid4(), "is_admin": True}                                   # not even an admin pins for someone else
  mine = await _render(db_user)
  app.dependency_overrides[require_auth] = lambda: other
  assert api.put(f"/videos/{mine}/pin").status_code == 404


async def test_pinned_videos_count_only_while_their_file_exists(db_user):
  render = await _render(db_user, pinned=True)
  assert await store.count_pinned(str(db_user["id"])) == 1
  await retention.purge_render_files([{"id": render}], "user_deleted", "deleted")
  assert await store.count_pinned(str(db_user["id"])) == 0                                    # deleted: unpinned, no longer counted
  assert (await db_execute("SELECT pinned_at FROM orphee_montage_renders WHERE id = %s", (render,)))[0]["pinned_at"] is None


async def test_a_pinned_video_never_expires_is_never_evicted_and_is_never_announced(db_user):
  old_pinned = await _render(db_user, pinned=True, finished=_ago(90))
  old_plain = await _render(db_user, finished=_ago(90))
  job_pinned = await _job(db_user, pinned=True, finished=_ago(90))
  job_plain = await _job(db_user, finished=_ago(90))
  mine = str(db_user["id"])

  def mine_only(rows):
    return {str(r["id"]) for r in rows if str(r["user_id"]) == mine}
  assert mine_only(await retention.find_expired_renders(30, user_id=mine)) == {old_plain}
  downloads = DownloadRetention(2, datetime(2000, 1, 1, tzinfo=timezone.utc), 30)
  assert mine_only(await retention.find_expired_jobs(downloads, user_id=mine)) == {job_plain}
  assert mine_only(await retention.find_expired_renders(0, user_id=mine, only_before_age_hours=24)) == {old_plain}   # quota eviction
  assert mine_only(await retention.find_renders_to_notify(30, 3)) == {old_plain}                                      # never an expiry email
  assert mine_only(await retention.find_expired_renders(30, user_id=mine, include_pinned=True)) == {old_plain, old_pinned}
  assert mine_only(await retention.find_expired_jobs(downloads, user_id=mine, include_pinned=True)) == {job_plain, job_pinned}


async def test_no_number_of_downloads_ever_removes_a_file(db_user):
  """The former `max_jobs` limit is gone: see tests/test_download_keep.py."""
  from app import job_store
  from app.storage import retention
  assert not hasattr(job_store, "db_cleanup_max_jobs") and not hasattr(retention, "list_available_jobs")


async def test_the_quota_eviction_takes_the_oldest_pinned_or_not_and_tolerates_the_overshoot(db_user):
  from app.storage import quota
  pinned = await _render(db_user, pinned=True, finished=_ago(60), size=900)
  plain = await _render(db_user, finished=_ago(50), size=900)
  recent = await _render(db_user, finished=_ago(hours=1), size=900)                                  # under 24 h: never removed
  first = await quota.evict_for_user({**db_user, "storage_quota_bytes": 1800}, [])             # 2700 bytes for a quota of 1800
  assert first.evicted == [pinned] and first.pinned == 1 and first.over_quota_bytes == 0       # the oldest goes, pin or not
  second = await quota.evict_for_user({**db_user, "storage_quota_bytes": 500}, [])             # 1800 left for a quota of 500
  assert second.evicted == [plain] and second.pinned == 0 and second.over_quota_bytes == 400   # the recent one is tolerated
  states = {str(r["id"]): r["file_state"] for r in await db_execute(
    "SELECT id, file_state FROM orphee_montage_renders WHERE id = ANY(%s::uuid[])", ([pinned, plain, recent],))}
  assert (states[pinned], states[plain], states[recent]) == ("evicted", "evicted", "available")


# ── Signed playback, regeneration, deleting the file ─────────────────────────

async def test_the_play_url_is_signed_for_both_kinds_and_serves_range_inline_or_as_a_download(api, db_user):
  render, job = await _render(db_user), await _job(db_user)
  for video, prefix in ((render, "/montage/videos/{}/file"), (job, "/jobs/{}/download")):
    signed = api.post(f"/videos/{video}/play-url").json()
    assert signed["url"].startswith(prefix.format(video) + "?token=") and signed["expires_at"]
    part = api.get(signed["url"], headers={"Range": "bytes=2-5"})
    assert part.status_code == 206 and part.content == b"2345" and part.headers["content-disposition"].startswith("inline")
    assert api.get(signed["url"] + "&download=1").headers["content-disposition"].startswith("attachment")
  gone = await _render(db_user, file_state="evicted", with_file=False)
  assert api.post(f"/videos/{gone}/play-url").status_code == 409


async def test_deleting_the_file_keeps_the_row_for_both_kinds_and_regenerate_is_offered(api, db_user):
  render, job = await _render(db_user, pinned=True), await _job(db_user)
  for video in (render, job):
    response = api.delete(f"/videos/{video}/file")
    assert response.status_code == 200 and response.json()["file_status"] == "deleted"
    assert api.delete(f"/videos/{video}/file").status_code == 409                              # already deleted
  items = {v["id"]: v for v in api.get("/videos?status=deleted").json()["items"]}
  assert set(items) == {render, job} and all(v["can_regenerate"] and not v["pinned"] for v in items.values())
  assert not os.path.exists(paths.render_final_path(render)) and not os.path.exists(paths.job_final_path(db_user["id"], job))
  assert (await db_execute("SELECT count(*)::int AS n FROM orphee_jobs WHERE id = %s", (job,)))[0]["n"] == 1


async def test_regenerate_dispatches_by_kind(api, db_user, monkeypatch):
  from app.routers import montage_renders, video
  calls = []

  async def regen_render(video_id, user):
    calls.append(("render", video_id))
    return {"ok": 1}

  async def regen_job(video_id, user):
    calls.append(("download", video_id))
    return {"ok": 2}
  monkeypatch.setattr(montage_renders, "regenerate_video", regen_render)
  monkeypatch.setattr(video, "regenerate_job", regen_job)
  render, job = await _render(db_user), await _job(db_user)
  assert api.post(f"/videos/{render}/regenerate").json() == {"ok": 1} and api.post(f"/videos/{job}/regenerate").json() == {"ok": 2}
  assert calls == [("render", render), ("download", job)]


# ── Partage v2 ───────────────────────────────────────────────────────────────

async def test_a_share_link_has_the_front_url_a_default_of_48_hours_and_one_active_link_per_video(api, db_user):
  video = await _render(db_user)
  assert api.get(f"/videos/{video}/share").json() == {"share": None}
  first = api.post(f"/videos/{video}/share")
  assert first.status_code == 201
  link = first.json()
  assert link["url"] == f"https://vexia.studio/v/{link['token']}" and link["duration"] == "48h" and len(link["token"]) >= 40
  assert 47.9 < (datetime.fromisoformat(link["expires_at"]) - datetime.now(timezone.utc)).total_seconds() / 3600 <= 48
  assert api.get(f"/videos/{video}/share").json()["share"]["token"] == link["token"]
  assert api.get("/videos").json()["items"][0]["share"]["token"] == link["token"]
  second = api.post(f"/videos/{video}/share", json={"duration": "7d"}).json()
  assert second["token"] != link["token"] and second["duration"] == "7d"
  assert api.get(f"/shared/{link['token']}").status_code == 404                                # the old one is revoked
  assert api.get(f"/shared/{second['token']}").status_code == 200
  rows = await db_execute("SELECT revoked_reason FROM orphee_video_shares WHERE video_id = %s ORDER BY created_at", (video,))
  assert [r["revoked_reason"] for r in rows] == ["replaced", None]                              # marked, never deleted


@pytest.mark.parametrize("duration,hours", [("24h", 24), ("48h", 48), ("7d", 168), ("until_file_expires", None)])
async def test_the_share_duration_is_chosen_by_the_owner(api, db_user, duration, hours):
  video = await _job(db_user, pinned=True)        # no file deadline: the link's own date shows (capping: test_download_ttl.py)
  link = api.post(f"/videos/{video}/share", json={"duration": duration}).json()
  if hours is None:
    assert link["expires_at"] is None
  else:
    assert abs((datetime.fromisoformat(link["expires_at"]) - datetime.now(timezone.utc)).total_seconds() / 3600 - hours) < 0.1
  assert api.post(f"/videos/{video}/share", json={"duration": "1h"}).status_code == 422


async def test_revoking_a_link_makes_it_invalid_at_once_and_is_idempotent(api, db_user):
  video = await _render(db_user)
  token = api.post(f"/videos/{video}/share").json()["token"]
  assert api.delete(f"/videos/{video}/share").json() == {"id": video, "revoked": True}
  assert api.delete(f"/videos/{video}/share").json()["revoked"] is False
  response = api.get(f"/shared/{token}")
  assert response.status_code == 404 and response.json()["detail"]["code"] == "SHARE_LINK_INVALID"
  assert api.get(f"/shared/{token}/file").status_code == 404
  assert api.get(f"/videos/{video}/share").json() == {"share": None}


async def test_two_simultaneous_shares_leave_exactly_one_active_link(db_user):
  video = await _render(db_user)
  await asyncio.gather(*(shares.create_share(str(db_user["id"]), "render", video, "24h") for _ in range(5)))
  active = await db_execute("SELECT count(*)::int AS n FROM orphee_video_shares WHERE video_id = %s AND revoked_at IS NULL", (video,))
  assert active[0]["n"] == 1


async def test_only_the_owner_shares_and_only_a_ready_video(api, db_user):
  gone = await _render(db_user, file_state="expired", with_file=False)
  refused = api.post(f"/videos/{gone}/share")
  assert refused.status_code == 409 and refused.json()["detail"]["code"] == "VIDEO_NOT_READY"
  mine = await _render(db_user)
  app.dependency_overrides[require_auth] = lambda: {**db_user, "id": uuid.uuid4(), "is_admin": True}
  for call in (api.post(f"/videos/{mine}/share"), api.get(f"/videos/{mine}/share"), api.delete(f"/videos/{mine}/share")):
    assert call.status_code == 404


async def test_the_public_page_describes_the_video_and_serves_it_with_range_without_any_login(api, db_user):
  video = await _render(db_user, title="Le clutch")
  token = api.post(f"/videos/{video}/share", json={"duration": "24h"}).json()["token"]
  app.dependency_overrides.clear()
  public = TestClient(app)                                                   # no header, no account
  info = public.get(f"/shared/{token}").json()
  assert (info["status"], info["kind"], info["title"], info["width"], info["height"], info["file_size_bytes"]) == \
         ("ready", "render", "Le clutch", 1080, 1920, 1000)
  assert info["file_url"] == f"/shared/{token}/file" and info["download_url"] == f"/shared/{token}/download"
  assert info["thumbnail_url"] == f"/shared/{token}/thumbnail" and info["link_expires_at"]
  part = public.get(info["file_url"], headers={"Range": "bytes=2-5"})
  assert part.status_code == 206 and part.content == b"2345" and part.headers["content-disposition"].startswith("inline")
  assert part.headers["accept-ranges"] == "bytes"
  download = public.get(info["download_url"])
  assert download.status_code == 200 and download.content == VIDEO_BYTES and download.headers["content-disposition"].startswith("attachment")
  assert public.get(info["thumbnail_url"]).content == b"jpg"
  assert "user_id" not in str(info) and "cost" not in str(info).lower()                  # nothing about the owner


async def test_a_shared_download_works_too_and_uses_the_platform_thumbnail(api, db_user):
  job = await _job(db_user, thumbnail="https://img.example/dl.jpg")
  token = api.post(f"/videos/{job}/share").json()["token"]
  info = TestClient(app).get(f"/shared/{token}").json()
  assert info["kind"] == "download" and info["thumbnail_url"] == "https://img.example/dl.jpg"
  assert TestClient(app).get(f"/shared/{token}/file", headers={"Range": "bytes=0-1"}).content == b"01"


async def test_an_expired_or_unknown_link_is_invalid_not_unavailable(api, db_user):
  video = await _render(db_user)
  token = api.post(f"/videos/{video}/share").json()["token"]
  await db_execute("UPDATE orphee_video_shares SET expires_at = now() - interval '1 minute' WHERE token = %s", (token,))
  for url in (f"/shared/{token}", f"/shared/{token}/file", f"/shared/{token}/download", f"/shared/{token}/thumbnail", "/shared/jamais-vu"):
    response = api.get(url)
    assert response.status_code == 404 and response.json()["detail"]["code"] == "SHARE_LINK_INVALID", url


@pytest.mark.parametrize("state", ["expired", "evicted", "deleted"])
async def test_a_valid_link_to_a_video_that_is_gone_says_the_video_is_unavailable(api, db_user, state):
  video = await _render(db_user, title="Disparue")
  token = api.post(f"/videos/{video}/share", json={"duration": "7d"}).json()["token"]
  await db_execute("UPDATE orphee_montage_renders SET file_state = %s WHERE id = %s", (state, video))
  for url in (f"/shared/{token}", f"/shared/{token}/file", f"/shared/{token}/download", f"/shared/{token}/thumbnail"):
    response = api.get(url)
    detail = response.json()["detail"]
    assert response.status_code == 410 and detail["code"] == "SHARE_VIDEO_UNAVAILABLE", url
    assert detail["status"] == state and detail["title"] == "Disparue"


async def test_a_file_missing_on_disk_is_unavailable_even_if_the_database_says_it_is_there(api, db_user):
  video = await _render(db_user)
  token = api.post(f"/videos/{video}/share").json()["token"]
  os.remove(paths.render_final_path(video))
  response = api.get(f"/shared/{token}")
  assert response.status_code == 410 and response.json()["detail"]["status"] == "expired"


async def test_until_file_expires_follows_the_file_a_pinned_video_never_ends(api, db_user):
  video = await _render(db_user, finished=_ago(10))
  token = api.post(f"/videos/{video}/share", json={"duration": "until_file_expires"}).json()["token"]
  link_end = datetime.fromisoformat(api.get(f"/shared/{token}").json()["link_expires_at"])
  assert abs((link_end - (datetime.now(timezone.utc) + timedelta(days=20))).total_seconds()) < 3600       # the file's end: 30 days after the render ended
  api.put(f"/videos/{video}/pin")
  assert api.get(f"/shared/{token}").json()["link_expires_at"] is None                                      # pinned: never
  await db_execute("UPDATE orphee_montage_renders SET pinned_at = NULL, file_state = 'expired' WHERE id = %s", (video,))
  response = api.get(f"/shared/{token}")
  assert response.status_code == 410 and response.json()["detail"]["code"] == "SHARE_VIDEO_UNAVAILABLE"      # the link is still valid, the file is not


async def test_a_shared_read_protects_the_file_from_expiry(api, db_user, touched):
  render, job = await _render(db_user), await _job(db_user)
  for video in (render, job):
    token = api.post(f"/videos/{video}/share").json()["token"]
    api.get(f"/shared/{token}/file", headers={"Range": "bytes=0-1"})
  assert touched["renders"] == [render]                  # the access is recorded (conftest: the log replaces the database write)


async def test_a_share_token_opens_nothing_else(api, db_user, monkeypatch):
  from app import auth
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  video = await _render(db_user)
  token = api.post(f"/videos/{video}/share").json()["token"]
  app.dependency_overrides.clear()
  public = TestClient(app)
  assert public.get(f"/montage/videos/{video}/file?token={token}").status_code == 403
  assert public.get(f"/videos/{video}", headers={"Authorization": f"Bearer {token}"}).status_code == 401
