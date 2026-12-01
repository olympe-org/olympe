"""Lot 2, library and projects. Real database (migrations 87, 88); real ffmpeg for the pictures."""
import json
import os
import pathlib
import subprocess


from app.storage import paths
from app.videos import extras
from conftest import db_execute

MIGRATION_88 = pathlib.Path(__file__).resolve().parents[2] / "athena" / "initdb"


async def _insert(table, **values):
  names = ", ".join(values)
  (row,) = await db_execute(
    f"INSERT INTO {table} ({names}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id", tuple(values.values()))
  return str(row["id"])


async def _analysis(user, **columns):
  return await _insert("orphee_clipper_sources", **{
    "user_id": user, "url": "https://youtu.be/an", "platform": "youtube", "status": "analyzed", "title": "Ma VOD",
    "channel_name": "Chaîne", "duration_seconds": 900, "requested_start_seconds": 100, "requested_end_seconds": 112, **columns})


async def _moment(source, score, start=101.0, end=108.5):
  return await _insert("orphee_clipper_moments", source_id=source, category="tension", score=score, format="short",
                       segments=json.dumps([{"start": start, "end": end}]), publish_title="t", display_title="t")


async def _render(user, scene, moment=None, **columns):
  scene_id = await _insert("orphee_montage_scenes", user_id=user, scene=json.dumps(scene), version=1,
                           lineage_id="00000000-0000-4000-8000-000000000001" if False else __import__("uuid").uuid4())
  batch = await _insert("orphee_montage_batches", user_id=user)
  return await _insert("orphee_montage_renders", user_id=user, batch_id=batch, scene_id=scene_id, moment_id=moment,
                       status="done", **columns)


async def test_the_history_gives_counts_scores_and_filters_by_rendered_clips(api, db_user):
  user = str(db_user["id"])
  with_clips, without = await _analysis(user), await _analysis(user, title="Sans clip")
  top = await _moment(with_clips, 91)
  await _moment(with_clips, 70, 109, 111)
  await _render(user, {"timeline": []}, moment=top)
  items = {i["source_id"]: i for i in api.get("/clipper/history").json()["items"]}
  first = items[with_clips]
  assert (first["moments_count"], first["clips_count"], first["moment_scores"]) == (2, 1, [91, 70])
  assert (first["channel_name"], first["duration_seconds"], first["retention_ends_at"]) == ("Chaîne", 900, None)
  assert first["files_expire_at"] and items[without]["clips_count"] == 0
  for value, expected in (("with", [with_clips]), ("without", [without])):
    page = api.get(f"/clipper/history?clips={value}").json()
    assert page["total"] == 1 and [i["source_id"] for i in page["items"]] == expected


async def test_a_project_is_created_once_from_a_kept_analysis_without_any_credit(api, db_user):
  user = str(db_user["id"])
  source = await _analysis(user)
  await _moment(source, 90)
  first, again = (api.post(f"/clipper/sources/{source}/project") for _ in range(2))
  assert first.status_code == 200, first.text
  assert first.json()["created"] and not again.json()["created"]
  assert again.json()["project_id"] == first.json()["project_id"]
  project = api.get(f"/projects/{first.json()['project_id']}").json()
  assert (project["type"], project["step"], project["title"]) == ("clips_ai", "selection", "Ma VOD")
  assert (await db_execute("SELECT count(*) AS n FROM orphee_credit_movements WHERE user_id = %s", (user,)))[0]["n"] == 0
  assert (await db_execute("SELECT count(*) AS n FROM orphee_tasks WHERE user_id = %s", (user,)))[0]["n"] == 0
  summary = api.get("/projects/recent").json()["items"][0]
  assert (summary["moments_count"], summary["clips_count"]) == (1, 0)
  unfinished = await _analysis(user, status="failed")
  assert api.post(f"/clipper/sources/{unfinished}/project").json()["detail"]["code"] == "SOURCE_NOT_ANALYZED"


async def test_another_accounts_analysis_is_not_found(api):
  assert api.post("/clipper/sources/00000000-0000-4000-8000-00000000dead/project").status_code == 404


def test_projects_without_a_source_are_hidden_not_deleted(api):
  empty = api.post("/projects", json={"type": "download"}).json()["id"]
  full = api.post("/projects", json={"type": "download", "source": {"url": "https://youtu.be/abc", "platform": "youtube"}}).json()["id"]
  for route in ("/projects", "/projects/recent"):
    assert [i["id"] for i in api.get(route).json()["items"]] == [full]
    assert {i["id"] for i in api.get(f"{route}?include_empty=true").json()["items"]} == {empty, full}
  assert api.get(f"/projects/{empty}").status_code == 200


async def test_each_video_says_where_it_comes_from(api, db_user):
  user = str(db_user["id"])
  source = await _analysis(user)
  moment = await _moment(source, 80)
  await _render(user, {"timeline": []}, moment=moment)
  ranking = await _render(user, {"components": [{"type": "ranked_list"}], "timeline": [{"source": {"url": "https://youtu.be/x"}}]})
  job = await _insert("orphee_jobs", user_id=user, status="done", title="dl", source_url="https://youtu.be/d",
                      source_title="Titre d'origine", source_channel="C2", thumbnail_url="https://img.example/d.jpg")
  items = api.get("/videos").json()["items"]
  by_origin = {i["origin"]: i for i in items}
  assert by_origin["clip"]["montage_type"] is None
  assert by_origin["clip"]["source"] == {"title": "Ma VOD", "channel": "Chaîne", "url": "https://youtu.be/an"}
  assert by_origin["montage"]["montage_type"] == "ranking" and by_origin["montage"]["id"] == ranking
  assert by_origin["montage"]["source"]["url"] == "https://youtu.be/x"
  assert by_origin["download"]["source"] == {"title": "Titre d'origine", "channel": "C2", "url": "https://youtu.be/d"}
  assert by_origin["download"]["thumbnail_url"] == "https://img.example/d.jpg" and by_origin["download"]["id"] == job


async def test_removing_a_video_takes_it_out_deletes_its_file_and_cuts_its_link(api, db_user):
  user = str(db_user["id"])
  job = await _insert("orphee_jobs", user_id=user, status="done", title="dl", finished_at="2026-11-28T10:00:00+00:00")
  path = paths.job_output_path(user, job, audio=False)
  os.makedirs(os.path.dirname(path))
  open(path, "wb").write(b"x" * 50)
  token = api.post(f"/videos/{job}/share", json={}).json()["token"]
  removed = api.delete(f"/videos/{job}")
  assert removed.status_code == 200, removed.text
  assert removed.json() == {"id": job, "removed": True, "freed_bytes": 50} and not os.path.exists(path)
  assert api.get("/videos").json()["total"] == 0 and api.get(f"/videos/{job}").status_code == 404
  assert api.get(f"/shared/{token}").status_code == 404 and api.delete(f"/videos/{job}").status_code == 404
  assert len(await db_execute("SELECT 1 FROM orphee_jobs WHERE id = %s", (job,))) == 1      # the row stays
  assert api.get("/tracking/history").json()["items"][0]["video_id"] is None


async def test_prepared_languages_cover_the_whole_default_passage_only(db_user):
  user = str(db_user["id"])
  source = await _analysis(user, audio_language_used="fr")
  ready, trimmed = await _moment(source, 90, 101.1234, 108.5), await _moment(source, 80, 109, 111)
  for moment, start, end in ((ready, 101.123, 108.5), (trimmed, 109.5, 111)):
    transcript = await _insert("orphee_clipper_extract_transcripts", moment_id=moment, start_seconds=start,
                               end_seconds=end, transcribe_model="m", status="done")
    await _insert("orphee_clipper_extract_translations", extract_transcript_id=transcript, language="en", model="m", status="done")
  assert await extras.prepared_languages(source, "fr") == {ready: ["en", "fr"]}


def test_frame_times_are_regular_and_never_closer_than_a_second():
  assert extras.frame_times(600, 60) == (10.0, [i * 10.0 for i in range(60)])
  assert extras.frame_times(3.2, 60)[1] == [0.0, 1.067, 2.133]


async def test_the_filmstrip_is_built_from_the_local_video(api, db_user):
  user = str(db_user["id"])
  source = await _analysis(user)
  assert api.get(f"/clipper/sources/{source}/filmstrip").json()["detail"]["code"] == "SOURCE_NOT_READY"
  video = paths.proxy_path(source)
  os.makedirs(os.path.dirname(video))
  subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=12:r=10", video], check=True)
  await db_execute("UPDATE orphee_clipper_sources SET proxy_path = %s WHERE id = %s", (video, source))
  body = api.get(f"/clipper/sources/{source}/filmstrip").json()
  assert (body["columns"], body["rows"], body["frame_width"], body["frame_height"]) == (10, 2, 160, 90)
  assert body["times"][:3] == [100.0, 101.0, 102.0] and len(body["times"]) == 12
  picture = api.get(body["image_url"])
  assert picture.status_code == 200 and picture.headers["content-type"] == "image/jpeg"
  assert api.get(body["image_url"].split("?")[0] + "?token=faux").status_code == 403


async def test_migration_88_finishes_only_the_projects_with_every_file_ready_and_can_be_undone(db_user):
  import psycopg
  from app.config import DATABASE_URL
  user = str(db_user["id"])

  async def project(urls, jobs):
    pid = await _insert("orphee_projects", user_id=user, type="download", step="launch", furthest_step="launch")
    for position, url in enumerate(urls):
      await _insert("orphee_project_sources", project_id=pid, url=url, platform="youtube", position=position)
    for url, state in jobs:
      await _insert("orphee_jobs", user_id=user, project_id=pid, source_url=url, status="done", file_state=state)
    return pid

  ready = await project(["a", "b"], [("a", "available"), ("b", "available")])
  partial = await project(["a", "b"], [("a", "available"), ("b", "expired")])
  empty = await project([], [])

  async def run(folder, suffix):
    script = next((MIGRATION_88.parent / folder).glob(f"88_*{suffix}")).read_text()
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True) as conn:
      await conn.execute(script)

  async def steps():
    rows = await db_execute("SELECT id::text, step, status FROM orphee_projects WHERE user_id = %s", (user,))
    return {r["id"]: (r["step"], r["status"]) for r in rows}

  for _ in range(2):                                       # idempotent
    await run("initdb", ".sql")
  assert await steps() == {ready: ("done", "done"), partial: ("launch", "active"), empty: ("launch", "active")}
  await run("initdb_down", ".down.sql")
  assert (await steps())[ready] == ("launch", "active")
  await run("initdb", ".sql")
