"""Confidentiality: the user routes only serve the caller's own data, administrators included; what
an administrator sees of others goes through /admin/users/{user_id}/... only.

Three real accounts (A, B, admin) on a real database. `ROUTES` classifies EVERY route of the
application: adding a route without classifying it here fails `test_every_route_is_classified`."""
import json
import os
import uuid

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth, config, media_tokens, task_queue
from app.main import app
from app.routers import tracking
from app.storage import paths
from conftest import db_execute

# ── Classification ───────────────────────────────────────────────────────────
PUBLIC = "public"        # no account, no account data (a share token or an e-mail link is its own key)
OWN = "own"              # no identifier of an account's item: serves or creates the CALLER's data
CATALOG = "catalog"      # takes an identifier of something shared by everybody
ADMIN = "admin"          # require_admin


def by_id(path_ids: str, body=None, query: str = "", token_only: bool = False):
  """An item of an account: B and the administrator get 404 on A's. `path_ids`: the path with
  {names} of A's items."""
  return {"url": path_ids, "body": body, "query": query, "token_only": token_only}


_PUBLICATION = {"title": "volé"}
ROUTES = {
  # public
  "GET /health": PUBLIC, "GET /metrics": PUBLIC, "GET /status": PUBLIC, "GET /clipper/costs": PUBLIC, "GET /clipper/costs/analysis": PUBLIC, "GET /offers": PUBLIC,
  "GET /montage/fonts/{key}": PUBLIC, "GET /mail-assets/logo.png": PUBLIC, "GET /jobs/preview": PUBLIC, "POST /access-requests": PUBLIC,
  "POST /auth/login": PUBLIC, "POST /auth/password/forgot": PUBLIC, "POST /auth/password/reset": PUBLIC,
  "POST /auth/email/confirm": PUBLIC, "GET /shared/{token}": PUBLIC, "GET /shared/{token}/file": PUBLIC,
  "GET /shared/{token}/download": PUBLIC, "GET /shared/{token}/thumbnail": PUBLIC,
  # the caller's own
  **{key: OWN for key in (
    "GET /auth/me", "GET /clipper/credits", "GET /clipper/history", "POST /clipper/probe", "POST /clipper/sources",
    "POST /jobs/download", "GET /jobs/last", "DELETE /me/account", "GET /me/credits/history",
    "GET /me/credits/history.csv", "GET /me/data-export", "POST /me/data-export", "POST /me/data-export/download-url",
    "POST /me/email",
    "POST /me/password", "GET /me/profile", "PATCH /me/profile", "DELETE /me/sessions", "GET /me/sessions",
    "GET /me/settings", "PATCH /me/settings", "GET /me/stats", "GET /me/stats/activity", "POST /montage/batches",
    "GET /montage/channel-crops", "GET /montage/config", "GET /montage/presets", "POST /montage/preview",
    "POST /montage/renders", "GET /montage/storage", "GET /montage/user-presets", "POST /montage/user-presets",
    "POST /montage/validate", "GET /projects", "POST /projects", "GET /projects/recent", "GET /tracking/active",
    "GET /tracking/history", "GET /tracking/stream", "GET /videos", "GET /youtube/search")},
  "GET /montage/presets/{preset_id}": CATALOG,
  # items of an account
  "GET /clipper/history/{source_id}": by_id("/clipper/history/{source}"),
  "GET /clipper/moments/{moment_id}/publication": by_id("/clipper/moments/{moment}/publication"),
  "PUT /clipper/moments/{moment_id}/publication": by_id("/clipper/moments/{moment}/publication", _PUBLICATION),
  "DELETE /clipper/moments/{moment_id}/publication": by_id("/clipper/moments/{moment}/publication"),
  "GET /clipper/moments/{moment_id}/thumbnail": by_id("/clipper/moments/{moment}/thumbnail"),
  "POST /clipper/moments/{moment_id}/transcribe": by_id("/clipper/moments/{moment}/transcribe"),
  "GET /clipper/sources/{source_id}": by_id("/clipper/sources/{source}"),
  "POST /clipper/sources/{source_id}/cancel": by_id("/clipper/sources/{source}/cancel"),
  "GET /clipper/sources/{source_id}/filmstrip": by_id("/clipper/sources/{source}/filmstrip"),
  "GET /clipper/sources/{source_id}/filmstrip/image": by_id("/clipper/sources/{source}/filmstrip/image"),
  "POST /clipper/sources/{source_id}/prepare": by_id("/clipper/sources/{source}/prepare"),
  "POST /clipper/sources/{source_id}/project": by_id("/clipper/sources/{source}/project"),
  "GET /clipper/sources/{source_id}/proxy": by_id("/clipper/sources/{source}/proxy", query="token=faux", token_only=True),
  "POST /clipper/sources/{source_id}/proxy-url": by_id("/clipper/sources/{source}/proxy-url"),
  "POST /clipper/sources/{source_id}/retry": by_id("/clipper/sources/{source}/retry", {}),
  "DELETE /jobs/{job_id}": by_id("/jobs/{job}"),
  "GET /jobs/{job_id}/download": by_id("/jobs/{job}/download"),
  "DELETE /jobs/{job_id}/file": by_id("/jobs/{job}/file"),
  "POST /jobs/{job_id}/regenerate": by_id("/jobs/{job}/regenerate"),
  "GET /jobs/{job_id}/thumbnail": by_id("/jobs/{job}/thumbnail"),
  "DELETE /me/sessions/{session_id}": by_id("/me/sessions/{session}"),
  "GET /me/data-export/{export_id}/file": by_id("/me/data-export/{export}/file", query="token=faux", token_only=True),
  "GET /montage/batches/{batch_id}": by_id("/montage/batches/{batch}"),
  "GET /montage/renders/{render_id}": by_id("/montage/renders/{render}"),
  "POST /montage/renders/{render_id}/cancel": by_id("/montage/renders/{render}/cancel"),
  "POST /montage/renders/{render_id}/retry": by_id("/montage/renders/{render}/retry", {}),
  "GET /montage/scenes/{scene_id}": by_id("/montage/scenes/{scene}"),
  "GET /montage/user-presets/{preset_id}": by_id("/montage/user-presets/{preset}"),
  "DELETE /montage/videos/{render_id}/file": by_id("/montage/videos/{render}/file"),
  "GET /montage/videos/{render_id}/file": by_id("/montage/videos/{render}/file"),
  "POST /montage/videos/{render_id}/regenerate": by_id("/montage/videos/{render}/regenerate"),
  "GET /montage/videos/{render_id}/thumbnail": by_id("/montage/videos/{render}/thumbnail"),
  "GET /projects/{project_id}": by_id("/projects/{project}"),
  "PATCH /projects/{project_id}": by_id("/projects/{project}", {"revision": 1, "title": "volé"}),
  "DELETE /projects/{project_id}": by_id("/projects/{project}"),
  "POST /projects/{project_id}/restore": by_id("/projects/{project}/restore"),
  "POST /projects/{project_id}/selections": by_id(
    "/projects/{project}/selections", {"source_id": "00000000-0000-4000-8000-000000000000", "kind": "range"}),
  "PATCH /projects/{project_id}/selections/{selection_id}": by_id("/projects/{project}/selections/{selection}", {"label": "x"}),
  "DELETE /projects/{project_id}/selections/{selection_id}": by_id("/projects/{project}/selections/{selection}"),
  "POST /projects/{project_id}/sources": by_id("/projects/{project}/sources", {"url": "https://youtu.be/vole", "platform": "youtube"}),
  "PATCH /projects/{project_id}/sources/{source_id}": by_id("/projects/{project}/sources/{project_source}", {"title": "volé"}),
  "DELETE /projects/{project_id}/sources/{source_id}": by_id("/projects/{project}/sources/{project_source}"),
  "GET /tracking/{kind}/{item_id}": by_id("/tracking/{kind}/{item}"),
  "GET /tracking/{kind}/{item_id}/stream": by_id("/tracking/{kind}/{item}/stream"),
  "GET /videos/{video_id}": by_id("/videos/{video}"),
  "DELETE /videos/{video_id}": by_id("/videos/{video}"),
  "DELETE /videos/{video_id}/file": by_id("/videos/{video}/file"),
  "PUT /videos/{video_id}/pin": by_id("/videos/{video}/pin"),
  "DELETE /videos/{video_id}/pin": by_id("/videos/{video}/pin"),
  "POST /videos/{video_id}/play-url": by_id("/videos/{video}/play-url"),
  "POST /videos/{video_id}/regenerate": by_id("/videos/{video}/regenerate"),
  "GET /videos/{video_id}/share": by_id("/videos/{video}/share"),
  "POST /videos/{video_id}/share": by_id("/videos/{video}/share", {}),
  "DELETE /videos/{video_id}/share": by_id("/videos/{video}/share"),
}


def application_routes() -> dict:
  found = {}
  for route in app.routes:
    if isinstance(route, APIRoute):
      for method in route.methods:
        found[f"{method} {route.path}"] = route
  return found


def _guards(dependant) -> set:
  names = set()
  for sub in dependant.dependencies:
    names.add(getattr(sub.call, "__name__", ""))
    names |= _guards(sub)
  return names


def test_every_route_is_classified_and_every_admin_route_is_guarded():
  routes = application_routes()
  admin_routes = {key for key in routes if key.split(" ", 1)[1].startswith("/admin/")}
  unclassified = sorted(set(routes) - set(ROUTES) - admin_routes)
  assert not unclassified, f"Nouvelle(s) route(s) à classer dans ROUTES : {unclassified}"
  assert not sorted(set(ROUTES) - set(routes)), "ROUTES cite des routes qui n'existent plus"
  for key in admin_routes:
    assert "require_admin" in _guards(routes[key].dependant), f"{key} sans require_admin"
  for key, kind in ROUTES.items():
    guards = _guards(routes[key].dependant)
    assert "require_admin" not in guards
    if kind in (OWN, CATALOG):
      assert "require_auth" in guards, f"{key} : classée « du compte » sans authentification"


# ── Three accounts ───────────────────────────────────────────────────────────

async def _insert(table, **values):
  names = ", ".join(values)
  (row,) = await db_execute(
    f"INSERT INTO {table} ({names}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id", tuple(values.values()))
  return str(row["id"])


def _write(path, content=b"contenu-prive"):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, "wb") as handle:
    handle.write(content)
  return path


async def _account(name, admin=False):
  user_id = str(uuid.uuid4())
  await db_execute(
    "INSERT INTO orphee_users (id, username, password_hash, email, is_admin, features) VALUES (%s, %s, 'x', %s, %s, '{clipper}')",
    (user_id, f"{name}-{user_id[:8]}", f"{name}-{user_id[:8]}@acces.test", admin))
  session = await _insert("orphee_sessions", user_id=user_id, expires_at="2099-01-01T00:00:00+00:00")
  token = auth.create_token(user_id, f"{name}-{user_id[:8]}", 0, session)
  return {"id": user_id, "session": session, "headers": {"Authorization": f"Bearer {token}"}}


async def _belongings(account, tag):
  """One of everything for an account; every text carries `tag`, to detect it in a leak."""
  user = account["id"]
  ids = {"session": account["session"]}
  ids["export"] = await _insert("orphee_data_exports", user_id=user, status="ready",
                                ready_at="2099-01-01T00:00:00+00:00", expires_at="2099-01-08T00:00:00+00:00")
  source = ids["source"] = await _insert(
    "orphee_clipper_sources", user_id=user, url=f"https://youtu.be/{tag}", platform="youtube", status="analyzed",
    title=f"{tag}-analyse", requested_start_seconds=0, requested_end_seconds=10)
  proxy = _write(paths.proxy_path(source))
  thumb = _write(os.path.join(paths.source_dir(source), "thumbs", "m.jpg"))
  await db_execute("UPDATE orphee_clipper_sources SET proxy_path = %s WHERE id = %s", (proxy, source))
  ids["moment"] = await _insert(
    "orphee_clipper_moments", source_id=source, category="tension", score=90, format="short", thumbnail_path=thumb,
    segments=json.dumps([{"start": 1, "end": 8}]), publish_title=f"{tag}-moment", display_title=f"{tag}-moment")
  ids["project"] = await _insert("orphee_projects", user_id=user, type="clips_ai", step="selection", title=f"{tag}-projet")
  ids["project_source"] = await _insert(
    "orphee_project_sources", project_id=ids["project"], url=f"https://youtu.be/{tag}", platform="youtube",
    title=f"{tag}-source", position=0, analysis_source_id=source)
  ids["selection"] = await _insert(
    "orphee_project_selections", project_id=ids["project"], project_source_id=ids["project_source"], kind="range",
    segments=json.dumps([{"start": 1, "end": 5}]), position=0, label=f"{tag}-passage")
  ids["scene"] = await _insert("orphee_montage_scenes", user_id=user, version=1, lineage_id=str(uuid.uuid4()),
                               scene=json.dumps({"timeline": [], "note": f"{tag}-scene"}))
  ids["batch"] = await _insert("orphee_montage_batches", user_id=user, title=f"{tag}-lot")
  render = ids["render"] = await _insert(
    "orphee_montage_renders", user_id=user, batch_id=ids["batch"], scene_id=ids["scene"], status="done",
    title=f"{tag}-rendu", project_id=ids["project"], finished_at="2026-11-28T10:00:00+00:00")
  await db_execute("UPDATE orphee_montage_renders SET output_path = %s, thumbnail_path = %s WHERE id = %s",
                   (_write(paths.render_final_path(render)), _write(paths.render_thumbnail_path(render)), render))
  ids["preset"] = await _insert("orphee_montage_user_presets", user_id=user, name=f"{tag}-preset", template="{}")
  job = ids["job"] = await _insert(
    "orphee_jobs", user_id=user, title=f"{tag}-telechargement", status="done", source_url=f"https://youtu.be/{tag}",
    finished_at="2026-11-28T10:00:00+00:00", local_thumbnail=True, project_id=ids["project"])
  _write(paths.job_final_path(user, job))
  _write(paths.job_thumbnail_path(user, job))
  return ids


@pytest.fixture
async def world(monkeypatch):
  monkeypatch.setattr(auth, "_FAIL_DELAY", 0)
  app.dependency_overrides.clear()
  try:
    await db_execute("SELECT 1 FROM orphee_admin_access_log LIMIT 1")
  except Exception:
    pytest.skip("Pas de PostgreSQL réel avec les migrations jusqu'à 90.")
  a, b, boss = await _account("a"), await _account("b"), await _account("admin", admin=True)
  theirs = await _belongings(a, "SECRETA")
  mine = await _belongings(boss, "BOSS")
  await _belongings(b, "BEE")
  yield {"a": a, "b": b, "admin": boss, "A": theirs, "ADMIN": mine, "client": TestClient(app)}
  for account in (a, b, boss):
    await db_execute("DELETE FROM orphee_tasks WHERE user_id = %s", (account["id"],))
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (account["id"],))
    await db_execute("DELETE FROM orphee_admin_access_log WHERE admin_user_id = %s", (account["id"],))


_TABLES = ("orphee_clipper_sources", "orphee_projects", "orphee_montage_renders", "orphee_montage_scenes",
           "orphee_montage_batches", "orphee_montage_user_presets", "orphee_jobs", "orphee_sessions",
           "orphee_video_shares", "orphee_tasks", "orphee_clipper_moment_publication")


async def _state(world):
  """Every row of A, plus the files: nobody else's call may change any of it."""
  user, ids = world["a"]["id"], world["A"]
  state = {}
  for table in _TABLES:
    state[table] = sorted(str(r) for r in await db_execute(f"SELECT * FROM {table} WHERE user_id = %s", (user,)))
  for table, column, value in (("orphee_clipper_moments", "source_id", ids["source"]),
                               ("orphee_project_sources", "project_id", ids["project"]),
                               ("orphee_project_selections", "project_id", ids["project"])):
    state[table] = sorted(str(r) for r in await db_execute(f"SELECT * FROM {table} WHERE {column} = %s", (value,)))
  state["files"] = [os.path.isfile(p) for p in (
    paths.proxy_path(ids["source"]), paths.render_final_path(ids["render"]), paths.job_final_path(user, ids["job"]))]
  return state


def _requests_for(key, spec, ids):
  """Concrete requests on A's items for one route."""
  url = spec["url"]
  if "{kind}" in url:
    for kind, item in (("download", ids["job"]), ("analysis", ids["source"]), ("render", ids["render"]),
                       ("source_files", ids["source"])):
      yield url.replace("{kind}", kind).replace("{item}", item)
    return
  items = [ids["render"], ids["job"]] if "{video}" in url else [None]
  for video in items:
    filled = url.format(**{**ids, "video": video})
    yield filled + (f"?{spec['query']}" if spec["query"] else "")


async def test_nobody_else_reaches_an_item_of_an_account_not_even_an_administrator(world):
  before = await _state(world)
  client, failures = world["client"], []
  for key, spec in ROUTES.items():
    if not isinstance(spec, dict):
      continue
    method = key.split(" ")[0]
    for url in _requests_for(key, spec, world["A"]):
      for who in ("b", "admin"):
        kwargs = {"headers": world[who]["headers"]}
        if spec["body"] is not None:
          kwargs["json"] = spec["body"]
        answer = client.request(method, url, **kwargs)
        expected = 403 if spec["token_only"] else 404       # a token-only route refuses the token itself
        if answer.status_code != expected or "SECRETA" in answer.text:
          failures.append(f"{who}: {method} {url} -> {answer.status_code} {answer.text[:160]}")
  assert not failures, "\n".join(failures)
  assert await _state(world) == before


def test_lists_and_summaries_only_ever_hold_the_callers_own_data(world):
  client, ids = world["client"], world["A"]
  leaks = [v for v in ids.values()] + ["SECRETA", world["a"]["id"]]
  checked = 0
  for key, kind in ROUTES.items():
    method, path = key.split(" ", 1)
    if kind != OWN or method != "GET" or "{" in path or path in ("/tracking/stream", "/youtube/search", "/montage/channel-crops"):
      continue
    for who in ("b", "admin"):
      answer = client.get(path, headers=world[who]["headers"])
      assert answer.status_code == 200, f"{path} {answer.status_code} {answer.text[:200]}"
      assert not [x for x in leaks if x in answer.text], f"{who} voit des données de A via {path}"
    checked += 1
  assert checked >= 18
  mine = client.get("/videos", headers=world["admin"]["headers"]).json()
  assert mine["total"] == 2 and {i["id"] for i in mine["items"]} == {world["ADMIN"]["render"], world["ADMIN"]["job"]}
  for query in (f"project_id={ids['project']}", "q=SECRETA"):
    assert client.get(f"/videos?{query}", headers=world["admin"]["headers"]).json()["total"] == 0


async def test_the_live_stream_only_carries_the_callers_own_tasks(world):
  from datetime import datetime, timezone
  for who, tag in (("admin", "BOSS"), ("b", "BEE")):
    (user,) = await db_execute("SELECT * FROM orphee_users WHERE id = %s", (world[who]["id"],))
    items = await tracking._feed(dict(user), datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert items and all(str(i["title"]).startswith(tag) for i in items)


def test_a_user_id_parameter_is_refused_not_ignored(world):
  client = world["client"]
  for route in ("/videos", "/clipper/history"):
    for who in ("admin", "b"):
      answer = client.get(f"{route}?user_id={world['a']['id']}", headers=world[who]["headers"])
      assert (answer.status_code, answer.json()["detail"]["code"]) == (400, "USER_ID_NOT_ALLOWED")


async def test_identifiers_sent_in_a_body_or_a_query_are_checked_too(world):
  client, ids = world["client"], world["A"]
  before = await _state(world)
  moment_scene = {"version": 1, "canvas": {"width": 1080, "height": 1920, "fps": 30}, "timeline": [{
    "source": {"type": "moment", "moment_id": ids["moment"], "start": 1, "end": 5},
    "slots": [{"shape": "16:9", "dest": {"x": 0, "y": 0.341797, "w": 1, "h": 0.316406}, "crop": {"x": 0, "y": 0, "w": 1, "h": 1}}]}]}
  for who in ("b", "admin"):
    headers = world[who]["headers"]
    assert client.get(f"/montage/channel-crops?moment_id={ids['moment']}", headers=headers).status_code == 404
    for path, body in (("/montage/preview", {"scene": moment_scene, "at": 1}), ("/montage/renders", {"scene": moment_scene}),
                       ("/montage/batches", {"source_id": ids["source"], "items": [{"moment_id": ids["moment"], "scene": moment_scene}]})):
      answer = client.post(path, json=body, headers=headers)
      assert answer.status_code in (404, 422) and "SECRETA" not in answer.text, f"{who} {path} {answer.status_code}"
    assert client.post("/montage/renders", json={"scene": moment_scene, "project_id": ids["project"]},
                       headers=headers).status_code == 404
    own_project = (client.post("/projects", json={"type": "clips_ai", "source": {"url": "https://youtu.be/z", "platform": "youtube"}},
                               headers=headers)).json()
    stolen = client.post(f"/projects/{own_project['id']}/selections", headers=headers,
                         json={"source_id": own_project["sources"][0]["id"], "kind": "moment", "moment_id": ids["moment"]})
    assert stolen.status_code == 422 and "SECRETA" not in stolen.text
  assert await _state(world) == before


# ── Admin routes ─────────────────────────────────────────────────────────────

def test_every_admin_route_answers_403_to_a_user(world):
  client = world["client"]
  for key, route in application_routes().items():
    method, path = key.split(" ", 1)
    if not path.startswith("/admin/"):
      continue
    url = path
    for name in route.param_convertors:
      url = url.replace("{" + name + "}", world["a"]["id"])
    answer = client.request(method, url, json={}, headers=world["b"]["headers"])
    assert answer.status_code == 403, f"{key} -> {answer.status_code}"


async def test_the_admin_video_routes_read_one_account_and_write_the_journal(world, monkeypatch):
  client, ids, headers = world["client"], world["A"], world["admin"]["headers"]
  base = f"/admin/users/{world['a']['id']}/videos"
  token = client.post(f"/videos/{ids['render']}/share", json={}, headers=world["a"]["headers"]).json()["token"]
  listing = client.get(base, headers=headers).json()
  assert listing["total"] == 2 and {i["id"] for i in listing["items"]} == {ids["render"], ids["job"]}
  for item in listing["items"]:
    assert item["share"] is None and item["file_url"] is None and token not in json.dumps(item)
    picture = client.get(item["thumbnail_url"])                          # no header: the address is enough
    assert picture.status_code == 200, item["thumbnail_url"]
  for video in (ids["render"], ids["job"]):
    detail = client.get(f"{base}/{video}", headers=headers)
    assert detail.status_code == 200 and detail.json()["share"] is None and token not in detail.text
    play = client.post(f"{base}/{video}/play-url", headers=headers).json()
    assert client.get(play["url"]).content == b"contenu-prive"
    assert client.get(play["url"] + "&download=1").headers["content-disposition"].startswith("attachment")
  touched = await db_execute("SELECT 1 FROM orphee_montage_renders WHERE id = %s AND last_downloaded_at IS NOT NULL", (ids["render"],))
  assert not touched, "la lecture par un admin ne compte pas comme un accès du propriétaire"
  rows = await db_execute("SELECT action, user_id::text, resource_id::text FROM orphee_admin_access_log WHERE admin_user_id = %s ORDER BY id",
                          (world["admin"]["id"],))
  assert [r["action"] for r in rows] == ["videos.list", "videos.detail", "videos.play_url", "videos.detail", "videos.play_url"]
  assert all(r["user_id"] == world["a"]["id"] for r in rows) and rows[1]["resource_id"] == ids["render"]
  # a video that is not that account's, an unknown account, and no write route at all
  wrong = f"/admin/users/{world['b']['id']}/videos/{ids['render']}"
  assert client.get(wrong, headers=headers).status_code == 404
  assert client.post(f"{wrong}/play-url", headers=headers).status_code == 404
  assert client.get(f"{base}/{world['ADMIN']['render']}", headers=headers).status_code == 404
  for unknown in (str(uuid.uuid4()), "pas-un-uuid"):
    assert client.get(f"/admin/users/{unknown}/videos", headers=headers).status_code == 404
  for method, suffix in (("DELETE", f"/{ids['render']}"), ("PUT", f"/{ids['render']}/pin"), ("POST", f"/{ids['render']}/share")):
    assert client.request(method, base + suffix, headers=headers).status_code in (404, 405)


async def test_nothing_is_shown_when_the_journal_cannot_be_written(world, monkeypatch):
  from app import admin_access

  async def broken(*args, **kwargs):
    raise RuntimeError("journal indisponible")

  monkeypatch.setattr(admin_access, "record", broken)
  client = TestClient(app, raise_server_exceptions=False)
  answer = client.get(f"/admin/users/{world['a']['id']}/videos", headers=world["admin"]["headers"])
  assert answer.status_code == 500 and "SECRETA" not in answer.text


async def test_a_playback_token_opens_one_video_only_and_dies_with_the_admin_role(world):
  client, ids, headers = world["client"], world["A"], world["admin"]["headers"]
  base = f"/admin/users/{world['a']['id']}/videos"
  url = client.post(f"{base}/{ids['render']}/play-url", headers=headers).json()["url"]
  token = url.split("token=")[1]
  other = await _insert("orphee_montage_renders", user_id=world["a"]["id"], batch_id=ids["batch"], scene_id=ids["scene"], status="done")
  await db_execute("UPDATE orphee_montage_renders SET output_path = %s WHERE id = %s", (paths.render_final_path(ids["render"]), other))
  for elsewhere in (f"/montage/videos/{other}/file", f"/montage/videos/{ids['render']}/thumbnail",
                    f"/jobs/{ids['job']}/download", f"/clipper/sources/{ids['source']}/proxy",
                    f"/montage/videos/{world['ADMIN']['render']}/file"):
    assert client.get(f"{elsewhere}?token={token}").status_code == 403, elsewhere
  assert client.get(url).status_code == 200
  claims = media_tokens.verify_media_token(token, media_tokens.KIND_RENDER_FILE, ids["render"])
  assert claims["adm"] is True and claims["own"] == world["a"]["id"]
  from datetime import datetime, timezone
  assert 0 < claims["exp"] - datetime.now(timezone.utc).timestamp() <= config.ADMIN_MEDIA_URL_TTL_MINUTES * 60 + 5
  await db_execute("UPDATE orphee_users SET is_admin = false WHERE id = %s", (world["admin"]["id"],))
  assert client.get(url).status_code == 403


async def test_a_token_without_the_admin_mark_never_opens_another_accounts_file(world):
  client, ids = world["client"], world["A"]
  for kind, url, resource in (
      (media_tokens.KIND_RENDER_FILE, f"/montage/videos/{ids['render']}/file", ids["render"]),
      (media_tokens.KIND_RENDER_THUMBNAIL, f"/montage/videos/{ids['render']}/thumbnail", ids["render"]),
      (media_tokens.KIND_JOB_FILE, f"/jobs/{ids['job']}/download", ids["job"]),
      (media_tokens.KIND_JOB_THUMBNAIL, f"/jobs/{ids['job']}/thumbnail", ids["job"]),
      (media_tokens.KIND_MOMENT_THUMBNAIL, f"/clipper/moments/{ids['moment']}/thumbnail", ids["moment"]),
      (media_tokens.KIND_SOURCE_PROXY, f"/clipper/sources/{ids['source']}/proxy", ids["source"]),
      (media_tokens.KIND_FILMSTRIP, f"/clipper/sources/{ids['source']}/filmstrip/image", ids["source"])):
    for who in ("admin", "b"):                         # even correctly signed, for the right resource
      token, _ = media_tokens.create_media_token(world[who]["id"], kind, resource, 1, 0, world[who]["session"])
      assert client.get(f"{url}?token={token}").status_code == 403, f"{who} {url}"
  # an unknown identifier answers like someone else's: no way to test whether it exists
  for url in (f"/montage/videos/{uuid.uuid4()}/file", f"/jobs/{uuid.uuid4()}/download"):
    assert client.get(f"{url}?token=faux").status_code == 403


async def test_signing_a_device_out_cuts_the_addresses_it_obtained(world):
  client, ids, owner = world["client"], world["A"], world["a"]
  second = await _insert("orphee_sessions", user_id=owner["id"], expires_at="2099-01-01T00:00:00+00:00")
  phone = {"Authorization": f"Bearer {auth.create_token(owner['id'], 'a', 0, second)}"}
  from_phone = client.post(f"/videos/{ids['render']}/play-url", headers=phone).json()["url"]
  from_listing = next(i for i in client.get("/videos", headers=phone).json()["items"] if i["id"] == ids["render"])["thumbnail_url"]
  from_laptop = client.post(f"/videos/{ids['render']}/play-url", headers=owner["headers"]).json()["url"]
  assert all(client.get(u).status_code == 200 for u in (from_phone, from_listing, from_laptop))
  assert client.delete(f"/me/sessions/{second}", headers=owner["headers"]).status_code == 204
  assert client.get(from_phone).status_code == 403 and client.get(from_listing).status_code == 403
  assert client.get(from_laptop).status_code == 200
  # and an administrator's address dies with the administrator's session
  admin_url = client.post(f"/admin/users/{owner['id']}/videos/{ids['render']}/play-url", headers=world["admin"]["headers"]).json()["url"]
  await db_execute("UPDATE orphee_sessions SET revoked_at = now() WHERE id = %s", (world["admin"]["session"],))
  assert client.get(admin_url).status_code == 403


async def test_the_former_bypass_actions_moved_under_the_admin_routes(world):
  client, ids, headers = world["client"], world["A"], world["admin"]["headers"]
  base = f"/admin/users/{world['a']['id']}"
  other = f"/admin/users/{world['b']['id']}"
  queue = f"q-{uuid.uuid4().hex[:8]}"
  await task_queue.enqueue_task("montage_render", queue, world["a"]["id"], {}, "montage_render", ids["render"])
  await db_execute("UPDATE orphee_montage_renders SET status = 'queued' WHERE id = %s", (ids["render"],))
  assert client.post(f"{other}/renders/{ids['render']}/cancel", headers=headers).status_code == 404
  assert client.post(f"{base}/renders/{ids['render']}/cancel", headers=headers).status_code == 200
  await db_execute("UPDATE orphee_montage_renders SET status = 'done' WHERE id = %s", (ids["render"],))
  assert client.delete(f"{other}/renders/{ids['render']}/file", headers=headers).status_code == 404
  assert client.delete(f"{base}/renders/{ids['render']}/file", headers=headers).status_code == 200
  assert client.post(f"{base}/analyses/{ids['source']}/prepare", headers=headers).json()["files_state"] == "ready"
  assert client.post(f"{base}/analyses/{ids['source']}/cancel", headers=headers).status_code == 409
  assert client.delete(f"{other}/jobs/{ids['job']}", headers=headers).status_code == 404
  assert client.delete(f"{base}/jobs/{ids['job']}", headers=headers).status_code == 200
  actions = {r["action"] for r in await db_execute(
    "SELECT action FROM orphee_admin_access_log WHERE admin_user_id = %s", (world["admin"]["id"],))}
  assert {"renders.cancel", "renders.delete_file", "analyses.prepare", "analyses.cancel", "jobs.delete"} <= actions
