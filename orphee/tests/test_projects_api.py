"""The projects API (routers/projects.py) on a real PostgreSQL database: idempotent partial saves, revisions,
invalidation rules, selections, archiving, access. Each test creates its own rows (see conftest.db_user)."""
import uuid

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import task_queue
from app.auth import require_auth
from app.main import app

from conftest import db_execute

pytestmark = pytest.mark.asyncio

URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
OTHER_URL = "https://www.youtube.com/watch?v=bbbbbbbbbbb"
SCENE = {"version": 1, "timeline": [], "texts": []}


def _create(client, type_="clips_ai", **extra):
  response = client.post("/projects", json={"type": type_, "source": {"url": URL, "title": "Un stream", "duration_seconds": 600,
                                                                        "channel_name": "Zerator"}, **extra})
  assert response.status_code == 201, response.text
  return response.json()


async def _clipper_source(user_id, project_id, url=URL, status="analyzed"):
  row = (await db_execute(
    "INSERT INTO orphee_clipper_sources (user_id, url, source_webpage_url, platform, status, project_id, steps) "
    "VALUES (%s, %s, %s, 'youtube', %s, %s, %s) RETURNING id",
    (user_id, url, url, status, project_id, Jsonb({}))))[0]
  return str(row["id"])


async def _moment(source_id, start=100.0, end=140.0, thumbnail=True):
  row = (await db_execute(
    "INSERT INTO orphee_clipper_moments (source_id, category, display_title, publish_title, segments, thumbnail_path, score) "
    "VALUES (%s, 'funny', 'Titre', 'Titre', %s, %s, 90) RETURNING id",
    (source_id, Jsonb([{"start": start, "end": end}]), "/x/thumb.jpg" if thumbnail else None)))[0]
  return str(row["id"])


# ── Creation, reading, lists ─────────────────────────────────────────────────

async def test_a_project_is_created_with_its_first_source_and_read_back(api):
  project = _create(api, title="  Mon clip  ")
  assert (project["type"], project["step"], project["status"], project["title"], project["revision"]) == \
         ("clips_ai", "source", "active", "Mon clip", 1)
  assert project["resume_url"] == f"https://vexia.studio/studio/{project['id']}?step=source"
  source, = project["sources"]
  assert (source["url"], source["platform"], source["title"], source["analysis_range"], source["analysis"]) == \
         (URL, "youtube", "Un stream", None, None)
  assert project["selections"] == [] and project["tasks"] == [] and project["videos"] == [] and project["states"] == {}
  assert api.get(f"/projects/{project['id']}").json()["sources"][0]["id"] == source["id"]


async def test_creation_validates_everything_before_writing(api):
  assert api.post("/projects", json={"type": "inconnu"}).status_code == 422
  for body in ({"type": "montage", "source": {"url": "pas une url"}}, {"type": "montage", "source": {"title": "sans url"}},
               {"type": "montage", "source": {"url": URL, "duration_seconds": 100, "analysis_range": {"start": 10, "end": 500}}},
               {"type": "montage", "states": {"source": {"schema_version": 9}}}):
    response = api.post("/projects", json=body)
    assert response.status_code == 422, body
    detail = response.json()["detail"]
    assert isinstance(detail, list) or detail["code"] == "PROJECT_INVALID"     # body shape (FastAPI) or business rule (catalogue)
  assert api.get("/projects").json()["total"] == 0          # nothing was created


async def test_the_list_filters_by_type_status_step_date_and_text(api):
  a = _create(api, "download", title="Alpha")
  b = _create(api, "montage", title="Beta")
  c = _create(api, "clips_ai", title="Gamma 100%")
  api.patch(f"/projects/{b['id']}", json={"step": "done"})
  assert {p["id"] for p in api.get("/projects").json()["items"]} == {a["id"], b["id"], c["id"]}
  assert [p["id"] for p in api.get("/projects?type=montage").json()["items"]] == [b["id"]]
  assert [p["id"] for p in api.get("/projects?status=done").json()["items"]] == [b["id"]]
  assert [p["id"] for p in api.get("/projects?step=source&order=title").json()["items"]] == [a["id"], c["id"]]
  assert [p["id"] for p in api.get("/projects?q=100%25").json()["items"]] == [c["id"]]          # a literal %, not a wildcard
  assert api.get("/projects?q=%25").json()["total"] == 1
  assert api.get("/projects?created_after=2999-01-01T00:00:00Z").json()["total"] == 0
  assert api.get("/projects?created_before=2999-01-01T00:00:00Z").json()["total"] == 3
  page = api.get("/projects?limit=1&offset=1&order=created_at").json()
  assert page["total"] == 3 and [p["id"] for p in page["items"]] == [b["id"]]
  assert api.get("/projects?type=nope").status_code == 422


async def test_recent_unfinished_projects_are_the_active_ones_latest_edit_first(api):
  first, second, third = (_create(api, title=t) for t in ("un", "deux", "trois"))
  api.patch(f"/projects/{third['id']}", json={"step": "done"})
  api.patch(f"/projects/{first['id']}", json={"title": "un (modifié)"})                         # climbs back to the top
  recent = api.get("/projects/recent").json()["items"]
  assert [p["id"] for p in recent] == [first["id"], second["id"]]
  assert api.get("/projects/recent?limit=1").json()["items"][0]["id"] == first["id"]


async def test_a_summary_carries_a_thumbnail_the_resume_link_and_counts(api, db_user):
  project = _create(api)
  summary = api.get("/projects").json()["items"][0]
  assert (summary["sources_count"], summary["selections_count"], summary["source_title"]) == (1, 0, "Un stream")
  assert "states" not in summary and "scene" not in summary and summary["resume_url"].endswith("?step=source")
  api.patch(f"/projects/{project['id']}/sources/{project['sources'][0]['id']}", json={"thumbnail_url": "https://img.example/t.jpg"})
  assert api.get("/projects").json()["items"][0]["thumbnail_url"] == "https://img.example/t.jpg"     # the platform's thumbnail
  analysis = await _clipper_source(db_user["id"], project["id"])
  moment = await _moment(analysis)
  await db_execute("UPDATE orphee_project_sources SET analysis_source_id = %s WHERE project_id = %s", (analysis, project["id"]))
  body = api.get("/projects").json()
  thumbnail = body["items"][0]["thumbnail_url"]                                                     # best moment: a server-signed URL
  assert thumbnail.startswith(f"/clipper/moments/{moment}/thumbnail?token=") and body["media_expires_at"]


# ── Auto-save: light and idempotent ──────────────────────────────────────────

async def test_a_patch_answers_a_light_acknowledgement_and_is_idempotent(api):
  project = _create(api)
  body = {"step": "selection", "states": {"selection": {"schema_version": 1, "ui": {"tab": "ia"}}}}
  first = api.patch(f"/projects/{project['id']}", json=body).json()
  assert set(first) == {"id", "type", "step", "furthest_step", "status", "title", "revision", "updated_at", "changed"}
  assert (first["step"], first["revision"], first["changed"]) == ("selection", 2, True)
  again = api.patch(f"/projects/{project['id']}", json=body).json()
  assert (again["revision"], again["changed"], again["updated_at"]) == (2, False, first["updated_at"])   # nothing written
  assert api.patch(f"/projects/{project['id']}", json={}).json()["changed"] is False
  assert api.get(f"/projects/{project['id']}").json()["states"]["selection"]["ui"] == {"tab": "ia"}


async def test_a_patch_only_touches_what_it_sends_and_a_state_replaces_the_previous_one(api):
  project = _create(api, title="Titre")
  pid = project["id"]
  api.patch(f"/projects/{pid}", json={"states": {"montage": {"schema_version": 1, "preset_id": "top", "ui": {"a": 1}},
                                                 "launch": {"schema_version": 1, "title": "Lancement"}}})
  api.patch(f"/projects/{pid}", json={"states": {"montage": {"schema_version": 1, "preset_id": "classic"}}})
  detail = api.get(f"/projects/{pid}").json()
  assert detail["title"] == "Titre"
  assert detail["states"]["montage"] == {"schema_version": 1, "preset_id": "classic", "ui": {}}      # replaced, not merged
  assert detail["states"]["launch"]["title"] == "Lancement"                                          # the other steps do not move
  api.patch(f"/projects/{pid}", json={"states": {"launch": None}})
  assert "launch" not in api.get(f"/projects/{pid}").json()["states"]


async def test_the_revision_detects_two_tabs_overwriting_each_other_but_never_a_replayed_save(api):
  project = _create(api)
  pid = project["id"]
  assert api.patch(f"/projects/{pid}", json={"title": "A", "revision": 1}).json()["revision"] == 2
  stale = api.patch(f"/projects/{pid}", json={"title": "B", "revision": 1})
  assert stale.status_code == 409
  assert stale.json()["detail"]["code"] == "PROJECT_REVISION_CONFLICT" and stale.json()["detail"]["revision"] == 2
  replay = api.patch(f"/projects/{pid}", json={"title": "A", "revision": 1})                        # lost answer, the front replays
  assert replay.status_code == 200 and replay.json()["changed"] is False
  assert api.get(f"/projects/{pid}").json()["title"] == "A"


async def test_invalid_patches_are_refused_with_the_failing_fields(api):
  pid = _create(api)["id"]
  for body in ({"step": "nope"}, {"type": "nope"}):
    assert api.patch(f"/projects/{pid}", json=body).status_code == 422
  response = api.patch(f"/projects/{pid}", json={"states": {"source": {"schema_version": 1, "bogus": 1}, "done": {"schema_version": 1}}})
  assert response.status_code == 422 and response.json()["detail"]["errors"]
  assert api.patch(f"/projects/{pid}", json={"scene": {"version": 7}}).status_code == 422
  assert api.patch(f"/projects/{pid}", json={"title": "x" * 500}).status_code == 422
  assert api.get(f"/projects/{pid}").json()["revision"] == 1                                         # no partial write


async def test_the_type_can_change_on_the_way_and_the_scene_is_kept(api):
  pid = _create(api, "download")["id"]
  api.patch(f"/projects/{pid}", json={"scene": SCENE, "type": "montage"})
  detail = api.get(f"/projects/{pid}").json()
  assert detail["type"] == "montage" and detail["scene"] == SCENE and detail["has_scene"]
  assert api.get(f"/projects/{pid}?scenes=false").json()["scene"] is None                           # the light variant
  assert api.patch(f"/projects/{pid}", json={"scene": None}).json()["changed"] is True
  assert api.get(f"/projects/{pid}").json()["scene"] is None


async def test_reaching_the_done_step_finishes_the_project_and_going_back_reopens_it(api):
  pid = _create(api)["id"]
  assert api.patch(f"/projects/{pid}", json={"step": "done"}).json()["status"] == "done"
  assert api.patch(f"/projects/{pid}", json={"step": "launch"}).json()["status"] == "active"


async def test_a_project_is_archived_not_deleted_and_can_be_restored(api, db_user):
  pid = _create(api)["id"]
  assert api.delete(f"/projects/{pid}").json()["status"] == "archived"
  assert (await db_execute("SELECT count(*)::int AS n FROM orphee_projects WHERE id = %s", (pid,)))[0]["n"] == 1   # toujours en base
  assert api.get("/projects").json()["total"] == 0 and api.get("/projects?status=archived").json()["total"] == 1
  assert api.get(f"/projects/{pid}").status_code == 200                                              # lisible
  blocked = api.patch(f"/projects/{pid}", json={"title": "x"})
  assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "PROJECT_ARCHIVED"
  assert api.post(f"/projects/{pid}/sources", json={"url": OTHER_URL}).status_code == 409
  assert api.post(f"/projects/{pid}/restore").json()["status"] == "active"
  assert api.patch(f"/projects/{pid}", json={"title": "x"}).status_code == 200


async def test_a_project_of_another_account_is_a_404_for_everything(api, db_user):
  pid = _create(api)["id"]
  intruder = (await db_execute(
    "INSERT INTO orphee_users (username, password_hash) VALUES (%s, 'x') RETURNING *", (f"intruder-{uuid.uuid4().hex[:8]}",)))[0]
  try:
    app.dependency_overrides[require_auth] = lambda: intruder
    client = TestClient(app)
    for call in (client.get(f"/projects/{pid}"), client.patch(f"/projects/{pid}", json={"title": "x"}), client.delete(f"/projects/{pid}"),
                 client.post(f"/projects/{pid}/restore"), client.post(f"/projects/{pid}/sources", json={"url": OTHER_URL}),
                 client.get("/projects/pas-un-uuid")):
      assert call.status_code == 404 and call.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
    assert client.get("/projects").json()["total"] == 0
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (intruder["id"],))


async def test_the_project_limit_per_user_is_enforced(api, monkeypatch):
  from app import config
  monkeypatch.setattr(config, "PROJECT_MAX_PER_USER", 2)
  first = _create(api)
  _create(api)
  refused = api.post("/projects", json={"type": "montage"})
  assert refused.status_code == 409 and refused.json()["detail"]["code"] == "PROJECT_LIMIT_REACHED"
  api.delete(f"/projects/{first['id']}")                                                              # archiving frees a slot
  assert api.post("/projects", json={"type": "montage"}).status_code == 201
  assert api.post(f"/projects/{first['id']}/restore").status_code == 409                              # mais pas plus


# ── Sources and invalidation rules ───────────────────────────────────────────

async def test_adding_a_source_is_idempotent_and_normalizes_the_url(api):
  project = _create(api)
  again = api.post(f"/projects/{project['id']}/sources", json={"url": URL + "&utm_source=x&si=tracking", "title": "autre"}).json()
  assert again["created"] is False and again["id"] == project["sources"][0]["id"]
  second = api.post(f"/projects/{project['id']}/sources", json={"url": OTHER_URL, "analysis_range": {"start": 5, "end": 60}}).json()
  assert second["created"] is True and second["position"] == 1 and second["analysis_range"] == {"start": 5.0, "end": 60.0}
  assert len(api.get(f"/projects/{project['id']}").json()["sources"]) == 2


async def test_the_number_of_sources_is_limited(api, monkeypatch):
  from app import config
  monkeypatch.setattr(config, "PROJECT_MAX_SOURCES", 1)
  project = _create(api)
  assert api.post(f"/projects/{project['id']}/sources", json={"url": OTHER_URL}).status_code == 409


async def test_changing_the_source_url_empties_its_selections_but_keeps_the_style_settings(api, db_user):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  api.patch(f"/projects/{pid}", json={"states": {"montage": {"schema_version": 1, "preset_id": "top"}}})
  other_source = api.post(f"/projects/{pid}/sources", json={"url": OTHER_URL, "duration_seconds": 300}).json()["id"]
  mine = api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "segments": [{"start": 10, "end": 20}],
                                                       "scene": SCENE}).json()["id"]
  kept = api.post(f"/projects/{pid}/selections", json={"source_id": other_source, "kind": "range", "segments": [{"start": 1, "end": 2}]}).json()["id"]
  analysis = await _clipper_source(db_user["id"], pid)
  await db_execute("UPDATE orphee_project_sources SET analysis_source_id = %s, analysis_start_seconds = 0, analysis_end_seconds = 100 WHERE id = %s",
                   (analysis, sid))

  changed = api.patch(f"/projects/{pid}/sources/{sid}?confirm=true",
                      json={"url": "https://www.youtube.com/watch?v=ccccccccccc", "title": "Nouvelle"}).json()
  assert changed["changed"] is True and changed["title"] == "Nouvelle" and changed["analysis"] is None and changed["analysis_range"] is None
  detail = api.get(f"/projects/{pid}").json()
  assert [s["id"] for s in detail["selections"]] == [kept]                                            # those of the changed source are set aside
  assert detail["states"]["montage"]["preset_id"] == "top"                                             # the style does not move
  row = (await db_execute("SELECT discarded_at, discarded_reason, scene, url_history FROM orphee_project_selections s "
                          "JOIN orphee_project_sources p ON p.id = s.project_source_id WHERE s.id = %s", (mine,)))[0]
  assert row["discarded_at"] and row["discarded_reason"] == "source_changed" and row["scene"] == SCENE   # marked, never deleted
  history = (await db_execute("SELECT url_history FROM orphee_project_sources WHERE id = %s", (sid,)))[0]["url_history"]
  assert [h["url"] for h in history] == [URL]
  assert api.patch(f"/projects/{pid}/sources/{sid}", json={"url": OTHER_URL}).status_code == 422       # already another source of the project


async def test_changing_the_analysis_range_marks_the_analysis_to_redo_and_keeps_the_old_one(api, db_user):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  first = api.patch(f"/projects/{pid}/sources/{sid}", json={"analysis_range": {"start": 0, "end": 300}}).json()
  assert first["analysis_range"] == {"start": 0.0, "end": 300.0} and first["analysis"] is None        # nothing to redo: never analysed
  analysis = await _clipper_source(db_user["id"], pid)
  await db_execute("UPDATE orphee_project_sources SET analysis_source_id = %s WHERE id = %s", (analysis, sid))
  same = api.patch(f"/projects/{pid}/sources/{sid}", json={"analysis_range": {"start": 0, "end": 300}}).json()
  assert same["changed"] is False and same["analysis"] == {"source_id": analysis, "stale": False}
  moved = api.patch(f"/projects/{pid}/sources/{sid}?confirm=true", json={"analysis_range": {"start": 100, "end": 400}}).json()
  assert moved["analysis"] == {"source_id": analysis, "stale": True}                                   # to redo
  assert (await db_execute("SELECT status FROM orphee_clipper_sources WHERE id = %s", (analysis,)))[0]["status"] == "analyzed"   # l'ancienne reste
  whole = api.patch(f"/projects/{pid}/sources/{sid}?confirm=true", json={"analysis_range": None}).json()
  assert whole["analysis_range"] is None and whole["analysis"]["stale"] is True
  assert api.patch(f"/projects/{pid}/sources/{sid}", json={"analysis_range": {"start": 0, "end": 9999}}).status_code == 422   # > duration (600)


async def test_a_new_analysis_from_the_project_becomes_the_current_one_and_is_no_longer_stale(api, db_user):
  from app.projects import service, store
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  old = await _clipper_source(db_user["id"], pid)
  await db_execute("UPDATE orphee_project_sources SET analysis_source_id = %s, analysis_stale = true WHERE id = %s", (old, sid))
  new = await _clipper_source(db_user["id"], pid, status="pending")
  row = await store.get_project(pid)
  await service.attach_analysis(row, {"id": new, "url": URL, "platform": "youtube", "title": "t"}, 10.0, 90.0)
  source = api.get(f"/projects/{pid}").json()["sources"][0]
  assert source["analysis"] == {"source_id": new, "stale": False} and source["analysis_range"] == {"start": 10.0, "end": 90.0}
  assert {t["id"] for t in api.get(f"/projects/{pid}").json()["tasks"]} == {old, new}               # the history keeps both
  # An analysis of a URL unknown to the project creates the matching source.
  await service.attach_analysis(row, {"id": await _clipper_source(db_user["id"], pid, OTHER_URL), "url": OTHER_URL,
                                      "platform": "youtube", "title": "Autre", "duration_seconds": 50}, None, None)
  assert {s["url"] for s in api.get(f"/projects/{pid}").json()["sources"]} == {URL, OTHER_URL}


async def test_removing_a_source_marks_it_and_discards_its_selections(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "segments": [{"start": 1, "end": 2}]})
  removed = api.delete(f"/projects/{pid}/sources/{sid}?confirm=true")
  assert removed.status_code == 200
  detail = api.get(f"/projects/{pid}").json()
  assert detail["sources"] == [] and detail["selections"] == []
  assert (await db_execute("SELECT removed_at FROM orphee_project_sources WHERE id = %s", (sid,)))[0]["removed_at"]
  assert api.patch(f"/projects/{pid}/sources/{sid}", json={"title": "x"}).status_code == 404
  assert api.post(f"/projects/{pid}/sources", json={"url": URL}).json()["created"] is True            # it can be put back


async def test_modifying_the_project_never_cancels_a_task_already_launched(api, db_user, monkeypatch):
  cancelled = []

  async def cancel(task_id):
    cancelled.append(task_id)
    return True
  monkeypatch.setattr(task_queue, "cancel_task", cancel)
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  running = await _clipper_source(db_user["id"], pid, status="analyzing")
  job = (await db_execute("INSERT INTO orphee_jobs (user_id, title, status, project_id) VALUES (%s, 'dl', 'downloading', %s) RETURNING id",
                          (db_user["id"], pid)))[0]["id"]
  api.patch(f"/projects/{pid}/sources/{sid}", json={"url": OTHER_URL})                                # change the source
  api.patch(f"/projects/{pid}/sources/{sid}", json={"analysis_range": {"start": 1, "end": 5}})
  api.patch(f"/projects/{pid}", json={"type": "download", "step": "source"})
  api.delete(f"/projects/{pid}")                                                                      # and even archive it
  assert cancelled == []
  assert (await db_execute("SELECT status FROM orphee_clipper_sources WHERE id = %s", (running,)))[0]["status"] == "analyzing"
  assert (await db_execute("SELECT status FROM orphee_jobs WHERE id = %s", (job,)))[0]["status"] == "downloading"


# ── Selections ───────────────────────────────────────────────────────────────

async def test_a_manual_range_is_validated_against_the_source_duration(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  ok = api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "label": " Passage ",
                                                      "segments": [{"start": 10, "end": 20}, {"start": 30, "end": 45.5}]})
  assert ok.status_code == 201
  body = ok.json()
  assert (body["kind"], body["label"], body["position"], body["moment_id"]) == ("range", "Passage", 0, None)
  assert body["segments"] == [{"start": 10.0, "end": 20.0}, {"start": 30.0, "end": 45.5}]
  for bad in ({"segments": [{"start": 10, "end": 900}]}, {"segments": [{"start": 20, "end": 10}]}, {"segments": None}, {"source_id": str(uuid.uuid4()),
              "segments": [{"start": 1, "end": 2}]}, {"moment_id": str(uuid.uuid4()), "segments": [{"start": 1, "end": 2}]}):
    response = api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", **bad})
    assert response.status_code == 422, bad


async def test_an_ai_moment_keeps_its_proposed_bounds_untouched_while_the_selection_adjusts_its_own(api, db_user):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  analysis = await _clipper_source(db_user["id"], pid)
  moment = await _moment(analysis, 100.0, 140.0)
  created = api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "moment", "moment_id": moment})
  assert created.status_code == 201 and created.json()["segments"] == [{"start": 100.0, "end": 140.0}]    # the proposed bounds by default
  assert created.json()["thumbnail_url"].startswith(f"/clipper/moments/{moment}/thumbnail?token=")        # the moment's signed thumbnail
  assert created.json()["original_segments"] == [{"start": 100.0, "end": 140.0}] and created.json()["modified"] is False
  adjusted = api.patch(f"/projects/{pid}/selections/{created.json()['id']}", json={"segments": [{"start": 95, "end": 150}]}).json()
  assert adjusted["segments"] == [{"start": 95.0, "end": 150.0}] and adjusted["changed"] is True
  assert adjusted["original_segments"] == [{"start": 100.0, "end": 140.0}] and adjusted["modified"] is True   # "AI proposal": no extra call
  detail = api.get(f"/projects/{pid}").json()["selections"][0]
  assert detail["original_segments"] == [{"start": 100.0, "end": 140.0}] and detail["segments"] == [{"start": 95.0, "end": 150.0}]
  back = api.patch(f"/projects/{pid}/selections/{created.json()['id']}", json={"segments": adjusted["original_segments"]}).json()
  assert back["modified"] is False                                                                          # going back to the original
  row = (await db_execute("SELECT segments FROM orphee_clipper_moments WHERE id = %s", (moment,)))[0]
  assert row["segments"] == [{"start": 100.0, "end": 140.0}]                                              # Gemini's moment did not change


async def test_a_moment_must_belong_to_an_analysis_of_this_source_in_this_project(api, db_user):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  elsewhere = await _clipper_source(db_user["id"], None)                                              # analyse hors projet
  other_url = await _clipper_source(db_user["id"], pid, OTHER_URL)                                    # another video
  for source in (elsewhere, other_url):
    response = api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "moment", "moment_id": await _moment(source)})
    assert response.status_code == 422 and response.json()["detail"]["errors"][0]["path"] == "moment_id"
  assert api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "moment"}).status_code == 422
  assert api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "moment", "moment_id": "pas-un-uuid"}).status_code == 422


async def test_changing_the_bounds_keeps_the_montage_of_the_extract_and_saving_twice_changes_nothing(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  selection = api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "segments": [{"start": 10, "end": 20}]}).json()["id"]
  saved = api.patch(f"/projects/{pid}/selections/{selection}", json={"scene": SCENE}).json()
  assert saved["changed"] is True and saved["has_scene"] is True and "scene" not in saved                # light answer
  moved = api.patch(f"/projects/{pid}/selections/{selection}", json={"segments": [{"start": 12, "end": 25}], "label": "Mieux"}).json()
  assert moved["changed"] is True and moved["has_scene"] is True                                           # the montage is kept
  assert api.patch(f"/projects/{pid}/selections/{selection}", json={"segments": [{"start": 12, "end": 25}]}).json()["changed"] is False
  full = api.get(f"/projects/{pid}").json()["selections"][0]
  assert full["scene"] == SCENE and full["segments"] == [{"start": 12.0, "end": 25.0}] and full["label"] == "Mieux"
  assert "scene" not in api.get(f"/projects/{pid}?scenes=false").json()["selections"][0]
  assert api.patch(f"/projects/{pid}/selections/{selection}", json={"scene": {"version": 3}}).status_code == 422
  assert api.patch(f"/projects/{pid}/selections/{selection}", json={"scene": None}).json()["has_scene"] is False


async def test_selections_are_ordered_discarded_and_limited(api, monkeypatch):
  from app import config
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  ids = [api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "segments": [{"start": i, "end": i + 1}]}).json()["id"]
         for i in range(3)]
  api.patch(f"/projects/{pid}/selections/{ids[2]}", json={"position": 0})
  api.patch(f"/projects/{pid}/selections/{ids[0]}", json={"position": 5})
  assert [s["id"] for s in api.get(f"/projects/{pid}").json()["selections"]] == [ids[2], ids[1], ids[0]]
  assert api.delete(f"/projects/{pid}/selections/{ids[1]}").status_code == 200
  assert len(api.get(f"/projects/{pid}").json()["selections"]) == 2
  assert (await db_execute("SELECT discarded_reason FROM orphee_project_selections WHERE id = %s", (ids[1],)))[0]["discarded_reason"] == "user"
  assert api.patch(f"/projects/{pid}/selections/{ids[1]}", json={"label": "x"}).status_code == 404
  assert api.delete(f"/projects/{pid}/selections/{ids[1]}").status_code == 404
  monkeypatch.setattr(config, "PROJECT_MAX_SELECTIONS", 2)
  assert api.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "segments": [{"start": 1, "end": 2}]}).status_code == 409


# ── Attached tasks and videos ────────────────────────────────────────────────

async def test_the_project_lists_its_analyses_downloads_renders_and_ready_videos(api, db_user):
  pid = _create(api)["id"]
  analysis = await _clipper_source(db_user["id"], pid)
  job = (await db_execute(
    "INSERT INTO orphee_jobs (user_id, title, status, project_id, finished_at) VALUES (%s, 'Téléchargement', 'done', %s, now()) RETURNING id",
    (db_user["id"], pid)))[0]["id"]
  batch = (await db_execute("INSERT INTO orphee_montage_batches (user_id, title, project_id) VALUES (%s, 'Lot', %s) RETURNING id",
                            (db_user["id"], pid)))[0]["id"]
  scene = (await db_execute("INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene) VALUES (%s, gen_random_uuid(), 1, '{}') RETURNING id",
                            (db_user["id"],)))[0]["id"]
  render = (await db_execute(
    "INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, status, title, project_id, finished_at) "
    "VALUES (%s, %s, %s, 'done', 'Clip', %s, now()) RETURNING id", (db_user["id"], batch, scene, pid)))[0]["id"]
  detail = api.get(f"/projects/{pid}").json()
  assert {(t["kind"], t["id"]) for t in detail["tasks"]} == {("analysis", analysis), ("download", str(job)), ("render", str(render))}
  assert detail["batches"][0]["id"] == str(batch)
  assert {(v["kind"], v["id"]) for v in detail["videos"]} == {("download", str(job)), ("render", str(render))}
  assert all(v["project_id"] == pid for v in detail["videos"])
  assert "cost" not in str(detail).lower()
