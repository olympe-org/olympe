"""A project's automatic name, confirmation before any loss, reached steps and type changes (UX spec 3.2).
Messages are pure (no database); the rest runs on PostgreSQL (migration 84 required, otherwise skipped)."""
from psycopg.types.json import Jsonb

from app import config
from app.projects import impacts
from app.projects.service import auto_title

from conftest import db_execute

URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
OTHER = "https://www.youtube.com/watch?v=bbbbbbbbbbb"


# ── Messages (purs) ─────────────────────────────────────────────────────────

def test_the_confirmation_text_is_the_one_of_the_spec():
  preview = impacts.build(impacts.REPLACE, selections=3, analysed=False, credits=None, style_kept=True)
  assert preview["requires_confirmation"] is True
  assert preview["confirmation_message"] == "Changer de vidéo va retirer tes 3 passages. Ton style de montage est conservé. Continuer ?"
  assert [i["code"] for i in preview["impacts"]] == ["selections_discarded"] and preview["impacts"][0]["count"] == 3
  assert [k["code"] for k in preview["kept"]] == ["montage_style"]


def test_one_passage_is_singular_and_removing_uses_its_own_wording():
  assert impacts.build(impacts.REMOVE, 1, False, None, False)["confirmation_message"] == "Retirer cette vidéo va retirer ton passage. Continuer ?"


def test_changing_the_range_of_an_analysed_source_shows_the_credit_cost_and_keeps_the_history():
  preview = impacts.build(impacts.RANGE, selections=4, analysed=True, credits=2, style_kept=True)
  assert preview["confirmation_message"] == ("Changer la plage d'analyse demande une nouvelle analyse (2 crédits). "
                                             "Les moments de l'ancienne analyse restent dans l'historique. Continuer ?")
  assert [i["code"] for i in preview["impacts"]] == ["analysis_outdated"] and preview["impacts"][0]["credits"] == 2   # the passages are NOT touched
  assert "1 crédit)" in impacts.build(impacts.RANGE, 0, True, 1, False)["confirmation_message"]


def test_replacing_an_analysed_source_also_detaches_its_analysis():
  preview = impacts.build(impacts.REPLACE, selections=0, analysed=True, credits=1, style_kept=False)
  assert [i["code"] for i in preview["impacts"]] == ["analysis_detached"]
  assert [k["code"] for k in preview["kept"]] == ["analysis_history"]


def test_the_impact_of_a_harmless_change_needs_no_confirmation():
  preview = impacts.build(impacts.REPLACE, selections=0, analysed=False, credits=None, style_kept=True)
  assert preview == {"requires_confirmation": False, "impacts": [], "kept": [], "confirmation_message": None}
  assert impacts.build(impacts.RANGE, 5, False, 1, True)["requires_confirmation"] is False           # never analysed: nothing to redo


def test_automatic_names():
  assert auto_title("clips_ai", "  Un super stream ") == "Un super stream"
  assert auto_title("montage", None) == "Nouveau montage"
  assert auto_title("download", "   ") == "Nouveau téléchargement"
  assert auto_title("clips_ai", "") == "Clips IA"
  long = auto_title("montage", "x" * 300)
  assert len(long) == config.PROJECT_TITLE_MAX_LENGTH and long.endswith("…")


# ── API (real database) ──────────────────────────────────────────────────────

def _create(client, type_="clips_ai", source=True, **extra):
  body = {"type": type_, **extra}
  if source:
    body["source"] = {"url": URL, "title": "Un stream", "duration_seconds": 600}
  response = client.post("/projects", json=body)
  assert response.status_code == 201, response.text
  return response.json()


def _selection(client, pid, sid, start=10, end=20, **extra):
  response = client.post(f"/projects/{pid}/selections", json={"source_id": sid, "kind": "range", "segments": [{"start": start, "end": end}], **extra})
  assert response.status_code == 201, response.text
  return response.json()["id"]


async def test_the_name_comes_from_the_first_source_or_from_the_type(api):
  assert _create(api)["title"] == "Un stream"
  assert _create(api, "montage", source=False)["title"] == "Nouveau montage"
  assert _create(api, "download", source=False)["title"] == "Nouveau téléchargement"
  assert _create(api, "clips_ai", source=False)["title"] == "Clips IA"
  assert _create(api, title="  Mon nom ")["title"] == "Mon nom"                    # a given name wins


async def test_a_project_can_be_renamed_but_never_left_without_a_name(api):
  pid = _create(api)["id"]
  assert api.patch(f"/projects/{pid}", json={"title": "Autre nom"}).json()["title"] == "Autre nom"
  refused = api.patch(f"/projects/{pid}", json={"title": "   "})
  assert refused.status_code == 422 and refused.json()["detail"]["errors"][0]["path"] == "title"
  assert api.get(f"/projects/{pid}").json()["title"] == "Autre nom"


async def test_an_old_project_without_a_title_still_shows_one(api, db_user):
  row = (await db_execute("INSERT INTO orphee_projects (user_id, type) VALUES (%s, 'montage') RETURNING id", (db_user["id"],)))[0]
  assert api.get(f"/projects/{row['id']}").json()["title"] == "Nouveau montage"
  assert api.get("/projects?include_empty=true").json()["items"][0]["title"] == "Nouveau montage"


async def test_going_back_to_a_reached_step_loses_nothing_and_remembers_the_furthest(api):
  pid = _create(api)["id"]
  assert api.get(f"/projects/{pid}").json()["furthest_step"] == "source"
  api.patch(f"/projects/{pid}", json={"step": "montage", "states": {"montage": {"schema_version": 1, "preset_id": "top"}}})
  assert api.get(f"/projects/{pid}").json()["furthest_step"] == "montage"
  sid = api.get(f"/projects/{pid}").json()["sources"][0]["id"]
  _selection(api, pid, sid)
  back = api.patch(f"/projects/{pid}?full=true", json={"step": "source"}).json()
  assert back["step"] == "source" and back["furthest_step"] == "montage"
  assert back["states"]["montage"]["preset_id"] == "top" and len(back["selections"]) == 1   # and loses nothing
  assert api.patch(f"/projects/{pid}", json={"step": "launch"}).json()["furthest_step"] == "launch"


async def test_the_type_only_changes_where_it_makes_sense(api):
  download, ai, montage = _create(api, "download")["id"], _create(api, "clips_ai")["id"], _create(api, "montage")["id"]
  assert api.patch(f"/projects/{download}", json={"type": "montage"}).json()["type"] == "montage"     # « Monter ce passage »
  for pid, forbidden in ((ai, "montage"), (montage, "clips_ai"), (montage, "download")):
    response = api.patch(f"/projects/{pid}", json={"type": forbidden})
    assert response.status_code == 422 and response.json()["detail"]["errors"][0]["path"] == "type", (pid, forbidden)
  assert api.get(f"/projects/{ai}").json()["type"] == "clips_ai"                                       # refused: nothing written
  assert api.patch(f"/projects/{ai}", json={"type": "download"}).json()["type"] == "download"         # "Download the raw extracts"
  assert api.patch(f"/projects/{montage}", json={"type": "montage"}).status_code == 200               # same type: allowed


async def test_replacing_a_source_with_passages_asks_for_confirmation_first(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  api.patch(f"/projects/{pid}", json={"states": {"montage": {"schema_version": 1, "preset_id": "top"}}})
  for start in (10, 30, 50):
    _selection(api, pid, sid, start, start + 5)
  body = {"url": OTHER}

  refused = api.patch(f"/projects/{pid}/sources/{sid}", json=body)
  assert refused.status_code == 409
  detail = refused.json()["detail"]
  assert detail["code"] == "PROJECT_CONFIRMATION_REQUIRED" and "confirm=true" in detail["action"]
  assert detail["message"] == "Changer de vidéo va retirer tes 3 passages. Ton style de montage est conservé. Continuer ?"
  assert detail["impacts"][0]["count"] == 3 and detail["kept"][0]["code"] == "montage_style"
  assert len(api.get(f"/projects/{pid}").json()["selections"]) == 3 and api.get(f"/projects/{pid}").json()["sources"][0]["url"] == URL

  preview = api.patch(f"/projects/{pid}/sources/{sid}?confirm=false", json=body).json()               # preview: nothing written
  assert preview["dry_run"] is True and preview["requires_confirmation"] is True and preview["confirmation_message"] == detail["message"]
  assert len(api.get(f"/projects/{pid}").json()["selections"]) == 3

  done = api.patch(f"/projects/{pid}/sources/{sid}?confirm=true", json=body)
  assert done.status_code == 200 and done.json()["url"] == OTHER
  after = api.get(f"/projects/{pid}").json()
  assert after["selections"] == [] and after["states"]["montage"]["preset_id"] == "top"               # style kept, passages removed
  discarded = await db_execute("SELECT discarded_reason FROM orphee_project_selections WHERE project_id = %s", (pid,))
  assert [r["discarded_reason"] for r in discarded] == ["source_changed"] * 3                          # marked, never deleted


async def test_a_harmless_change_needs_no_confirmation(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  assert api.patch(f"/projects/{pid}/sources/{sid}", json={"url": OTHER}).status_code == 200           # neither passages nor analysis
  assert api.patch(f"/projects/{pid}/sources/{sid}", json={"title": "Autre titre"}).status_code == 200
  preview = api.patch(f"/projects/{pid}/sources/{sid}?confirm=false", json={"title": "x"}).json()
  assert preview["dry_run"] is True and preview["requires_confirmation"] is False and preview["impacts"] == []


async def test_changing_the_range_of_an_analysed_source_shows_the_cost_and_keeps_the_passages(api, db_user, monkeypatch):
  monkeypatch.setattr(config, "CLIPPER_ANALYSIS_CREDITS_PER_MINUTE", 2)
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  _selection(api, pid, sid)
  analysis = (await db_execute(
    "INSERT INTO orphee_clipper_sources (user_id, url, source_webpage_url, platform, status, project_id, steps) "
    "VALUES (%s, %s, %s, 'youtube', 'analyzed', %s, %s) RETURNING id", (db_user["id"], URL, URL, pid, Jsonb({}))))[0]["id"]
  await db_execute("UPDATE orphee_project_sources SET analysis_source_id = %s WHERE id = %s", (analysis, sid))
  new_range = {"analysis_range": {"start": 100, "end": 300}}

  refused = api.patch(f"/projects/{pid}/sources/{sid}", json=new_range).json()["detail"]
  assert refused["message"] == ("Changer la plage d'analyse demande une nouvelle analyse (8 crédits). "
                                "Les moments de l'ancienne analyse restent dans l'historique. Continuer ?")
  assert refused["impacts"][0]["credits"] == 8                                                 # 200 s = 4 minutes
  applied = api.patch(f"/projects/{pid}/sources/{sid}?confirm=true", json=new_range).json()
  assert applied["analysis"]["stale"] is True
  assert len(api.get(f"/projects/{pid}").json()["selections"]) == 1                                    # the passages stay


async def test_removing_a_source_follows_the_same_confirmation(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  _selection(api, pid, sid)
  assert api.delete(f"/projects/{pid}/sources/{sid}").status_code == 409
  preview = api.delete(f"/projects/{pid}/sources/{sid}?confirm=false").json()
  assert preview["dry_run"] is True and preview["confirmation_message"] == "Retirer cette vidéo va retirer ton passage. Continuer ?"
  assert api.get(f"/projects/{pid}").json()["sources"] != []
  assert api.delete(f"/projects/{pid}/sources/{sid}?confirm=true").status_code == 200
  empty = _create(api)
  assert api.delete(f"/projects/{empty['id']}/sources/{empty['sources'][0]['id']}").status_code == 200   # nothing to lose: straight through


async def test_invalid_changes_are_still_refused_before_any_confirmation(api):
  project = _create(api)
  pid, sid = project["id"], project["sources"][0]["id"]
  assert api.patch(f"/projects/{pid}/sources/{sid}?confirm=false", json={"analysis_range": {"start": 0, "end": 9999}}).status_code == 422
