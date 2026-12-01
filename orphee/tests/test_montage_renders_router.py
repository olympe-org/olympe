"""routers/montage_renders.py: launch, follow, cancel, relaunch, batches, versioned scenes, personal presets,
crops, My videos. In-memory store, simulated queue: no database and no real render here.
Each endpoint has a visibility test (never a cost or a token)."""
import json

import pytest
from fastapi.testclient import TestClient

from app import admin_settings, clipper_store, task_queue, task_cancel
from app.auth import require_auth
from app.main import app
from app.montage.limits import SceneLimits
from app.services import budget

import montage_store_fake
from montage_fixtures import clip, scene, slot, subtitle_track
from patching import patch_package

USER = {"id": "u1", "is_admin": False, "username": "u"}
OTHER = {"id": "u2", "is_admin": False, "username": "o"}
ADMIN = {"id": "a1", "is_admin": True, "username": "a"}
MOMENT_ID = "11111111-1111-1111-1111-111111111111"
SOURCE_ID = "s1"


def _async(value):
  async def f(*a, **kw):
    return value
  return f


def _assert_no_cost(payload) -> None:
  dumped = json.dumps(payload).lower()
  assert "cost" not in dumped and "token" not in dumped and "price" not in dumped


@pytest.fixture
def env(monkeypatch, no_regeneration_guard):
  store = montage_store_fake.install(monkeypatch)
  state = {"user": USER, "kill_switch": False, "enqueued": [], "cancelled": [], "task": None}

  async def get_effective(key, fallback, as_of=None):
    return state["kill_switch"] if key == "kill_switch_renders" else fallback

  async def enqueue(**kw):
    state["enqueued"].append(kw)
    return f"task-{len(state['enqueued'])}"

  async def moment(moment_id):
    return {"id": moment_id, "user_id": "u1", "source_id": SOURCE_ID, "platform": "youtube", "channel_id": "UC1",
            "channel_name": "Chaîne", "audio_language_used": "fr", "url": "https://youtu.be/x", "publish_title": "T"}

  monkeypatch.setattr(admin_settings, "get_effective", get_effective)
  monkeypatch.setattr("app.routers.montage_renders.load_limits", _async(SceneLimits()))
  patch_package(monkeypatch, task_queue, "enqueue_task", enqueue)
  monkeypatch.setattr(task_cancel, "cancel", lambda tid: state["cancelled"].append(tid) or _async(True)())
  patch_package(monkeypatch, task_queue, "get_latest_task_for_entity", lambda *a: _async(state["task"])())
  patch_package(monkeypatch, clipper_store, "db_get_moment_for_montage", moment)
  monkeypatch.setattr(budget, "assert_ai_spend_allowed", _async(None))
  app.dependency_overrides[require_auth] = lambda: state["user"]
  yield store, state, TestClient(app)
  app.dependency_overrides.clear()


def _moment_scene(**kw):
  return scene(clips=[clip(10, 20, source_type="moment")], **kw)


# ── Lancer ──────────────────────────────────────────────────────────────────

def test_create_render_enqueues_one_task_and_versions_the_scene(env):
  store, state, client = env
  response = client.post("/montage/renders", json={"scene": _moment_scene(), "title": "Mon short"})
  assert response.status_code == 201
  body = response.json()
  assert body["status"] == "queued" and body["video"] is None
  _assert_no_cost(body)
  assert state["enqueued"][0]["task_type"] == "montage_render"
  assert state["enqueued"][0]["payload"] == {"render_id": body["id"]}
  assert store.scenes[body["scene_id"]]["version"] == 1
  assert store.crops and store.crops[0]["channel_id"] == "UC1"  # crop remembered per channel


def test_render_launch_does_not_touch_credits(env, monkeypatch):
  _, _, client = env
  patch_package(monkeypatch, clipper_store, "db_record_launch", lambda *a: pytest.fail("crédit consommé"))
  assert client.post("/montage/renders", json={"scene": _moment_scene()}).status_code == 201


def test_kill_switch_refuses_new_renders(env):
  _, state, client = env
  state["kill_switch"] = True
  response = client.post("/montage/renders", json={"scene": _moment_scene()})
  assert response.status_code == 503 and response.json()["detail"]["code"] == "RENDERS_DISABLED"
  assert state["enqueued"] == []


def test_invalid_scene_is_rejected_before_any_write(env):
  store, state, client = env
  response = client.post("/montage/renders", json={"scene": scene(clips=[clip(5, 1)])})
  assert response.status_code == 422 and response.json()["detail"]["code"] == "SCENE_INVALID"
  assert store.renders == {} and state["enqueued"] == []


def _wrong_ratio_scene():
  """A 16:9 shape but the zone is the whole 9:16 canvas (the engine would crop in the centre)."""
  return scene(clips=[clip(10, 20, source_type="moment", slots=[{**slot("16:9"), "dest": {"x": 0, "y": 0, "w": 1, "h": 1}}])])


def test_launch_refuses_a_layer_whose_zone_does_not_have_the_shape_ratio(env):
  store, state, client = env
  response = client.post("/montage/renders", json={"scene": _wrong_ratio_scene()})
  assert response.status_code == 422
  detail = response.json()["detail"]
  assert detail["code"] == "SCENE_INVALID"
  assert detail["errors"][0]["path"] == "timeline[0].slots[0].dest"
  assert "ratio de la forme 16:9" in detail["errors"][0]["message"]
  assert store.renders == {} and store.scenes == {} and state["enqueued"] == []  # nothing is written or queued


def test_batch_refuses_everything_when_one_extract_has_a_wrong_zone(env):
  store, state, client = env
  items = [{"moment_id": MOMENT_ID, "scene": _moment_scene()}, {"moment_id": MOMENT_ID, "scene": _wrong_ratio_scene()}]
  response = client.post("/montage/batches", json={"source_id": SOURCE_ID, "items": items})
  assert response.status_code == 422
  [item] = response.json()["detail"]["items"]
  assert item["index"] == 1 and item["errors"][0]["path"] == "timeline[0].slots[0].dest"
  assert store.renders == {} and state["enqueued"] == []


def test_retry_with_a_wrong_zone_is_refused_and_keeps_the_old_render(env):
  store, state, client = env
  first = client.post("/montage/renders", json={"scene": _moment_scene()}).json()
  store.renders[first["id"]]["status"] = "failed"
  response = client.post(f"/montage/renders/{first['id']}/retry", json={"scene": _wrong_ratio_scene()})
  assert response.status_code == 422 and len(store.renders) == 1 and len(state["enqueued"]) == 1


def test_user_preset_with_a_wrong_zone_is_refused(env):
  store, _, client = env
  response = client.post("/montage/user-presets", json={"name": "x", "scene": _wrong_ratio_scene()})
  assert response.status_code == 422 and store.presets == {}


def test_someone_elses_moment_is_refused(env):
  _, state, client = env
  state["user"] = OTHER
  response = client.post("/montage/renders", json={"scene": _moment_scene()})
  assert response.status_code == 422
  assert response.json()["detail"]["errors"][0]["path"] == "timeline[0].source.moment_id"


def test_translation_budget_is_checked_at_launch(env, monkeypatch):
  _, state, client = env
  async def capped():
    from app.services.clipper_errors import ClipperError
    raise ClipperError("BUDGET_CAP_REACHED", "Plafond atteint")
  monkeypatch.setattr(budget, "assert_ai_spend_allowed", capped)
  payload = scene(subtitles=[subtitle_track("en")], clips=[clip(10, 20, source_type="moment", subtitles_enabled=True)])
  response = client.post("/montage/renders", json={"scene": payload})
  assert response.status_code == 503 and response.json()["detail"]["code"] == "BUDGET_CAP_REACHED"


# ── Suivre, annuler, relancer ───────────────────────────────────────────────

def test_get_render_visibility(env):
  _, state, client = env
  render_id = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  state["task"] = {"id": "t1", "status": "running", "attempt": 1, "max_attempts": 3, "error": "détail"}
  user_view = client.get(f"/montage/renders/{render_id}").json()
  assert "task" not in user_view and "user_id" not in user_view
  _assert_no_cost(user_view)
  for stranger in (ADMIN, OTHER):                       # an administrator is a stranger here
    state["user"] = stranger
    assert client.get(f"/montage/renders/{render_id}").status_code == 404
  state["user"] = {**ADMIN, "id": "u1"}                 # an admin keeps the admin fields on its OWN render
  own_view = client.get(f"/montage/renders/{render_id}").json()
  assert own_view["task"]["attempt"] == 1 and own_view["user_id"] == "u1"
  _assert_no_cost(own_view)


def test_cancel_running_render(env):
  _, state, client = env
  render_id = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  state["task"] = {"id": "t9", "status": "running"}
  response = client.post(f"/montage/renders/{render_id}/cancel")
  assert response.status_code == 200 and state["cancelled"] == ["t9"]
  _assert_no_cost(response.json())


def test_cancel_finished_render_is_a_conflict(env):
  store, state, client = env
  render_id = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  store.renders[render_id]["status"] = "done"
  state["task"] = {"id": "t9", "status": "done"}
  assert client.post(f"/montage/renders/{render_id}/cancel").status_code == 409


def test_retry_with_a_modified_scene_creates_a_new_version_and_keeps_the_old_render(env):
  store, state, client = env
  first = client.post("/montage/renders", json={"scene": _moment_scene()}).json()
  store.renders[first["id"]]["status"] = "failed"
  modified = _moment_scene(background={"type": "color", "color": "0x000000"})
  retried = client.post(f"/montage/renders/{first['id']}/retry", json={"scene": modified}).json()
  assert retried["previous_render_id"] == first["id"] and retried["id"] != first["id"]
  old_scene, new_scene = store.scenes[first["scene_id"]], store.scenes[retried["scene_id"]]
  assert (old_scene["lineage_id"], old_scene["version"], new_scene["version"]) == (new_scene["lineage_id"], 1, 2)
  assert store.renders[first["id"]]["status"] == "failed"  # the old render is kept as is
  _assert_no_cost(retried)


def test_retry_without_scene_reuses_the_same_version(env):
  store, _, client = env
  first = client.post("/montage/renders", json={"scene": _moment_scene()}).json()
  store.renders[first["id"]]["status"] = "cancelled"
  retried = client.post(f"/montage/renders/{first['id']}/retry", json={}).json()
  assert retried["scene_id"] == first["scene_id"]


def test_retry_of_a_running_render_is_a_conflict(env):
  _, _, client = env
  first = client.post("/montage/renders", json={"scene": _moment_scene()}).json()
  assert client.post(f"/montage/renders/{first['id']}/retry", json={}).status_code == 409


# ── Lots ────────────────────────────────────────────────────────────────────

def test_batch_of_three_extracts_creates_three_independent_renders(env):
  store, state, client = env
  items = [{"moment_id": MOMENT_ID, "scene": _moment_scene()} for _ in range(3)]
  response = client.post("/montage/batches", json={"source_id": SOURCE_ID, "title": "Lot", "items": items})
  assert response.status_code == 201
  body = response.json()
  assert body["status"] == "running" and len(body["renders"]) == 3 and len(state["enqueued"]) == 3
  _assert_no_cost(body)
  assert client.get(f"/montage/batches/{body['id']}").json()["counts"]["queued"] == 3


def test_batch_is_validated_entirely_before_launching_anything(env):
  store, state, client = env
  items = [
    {"moment_id": MOMENT_ID, "scene": _moment_scene()},
    {"moment_id": MOMENT_ID, "scene": scene(clips=[clip(5, 1, source_type="moment")])},
    {"moment_id": MOMENT_ID, "scene": _moment_scene(texts=[{"bad": True}])},
  ]
  response = client.post("/montage/batches", json={"source_id": SOURCE_ID, "items": items})
  assert response.status_code == 422
  detail = response.json()["detail"]
  assert [i["index"] for i in detail["items"]] == [1, 2]
  assert store.renders == {} and state["enqueued"] == []


def test_batch_rejects_extracts_from_another_analysis(env):
  _, _, client = env
  response = client.post("/montage/batches", json={"source_id": "other-source", "items": [
    {"moment_id": MOMENT_ID, "scene": _moment_scene()},
  ]})
  assert response.status_code == 422


# ── Scenes, presets, crops ───────────────────────────────────────────────────

def test_scene_versions_endpoint(env):
  _, state, client = env
  render = client.post("/montage/renders", json={"scene": _moment_scene()}).json()
  body = client.get(f"/montage/scenes/{render['scene_id']}").json()
  assert body["version"] == 1 and len(body["versions"]) == 1
  _assert_no_cost(body)
  state["user"] = OTHER
  assert client.get(f"/montage/scenes/{render['scene_id']}").status_code == 404


def test_user_preset_is_saved_without_sources(env):
  _, _, client = env
  created = client.post("/montage/user-presets", json={"name": "Mon style", "scene": _moment_scene()}).json()
  assert "source" not in json.dumps(created["template"])
  assert created["template"]["clip_template"]["slots"]
  assert [p["id"] for p in client.get("/montage/user-presets").json()] == [created["id"]]
  _assert_no_cost(client.get(f"/montage/user-presets/{created['id']}").json())


def test_channel_crops_are_proposed_for_the_next_render(env):
  _, _, client = env
  client.post("/montage/renders", json={"scene": _moment_scene()})
  body = client.get(f"/montage/channel-crops?moment_id={MOMENT_ID}").json()
  assert body["channel_id"] == "UC1" and body["slots"][0]["shape"] == "16:9"
  _assert_no_cost(body)


# ── Video files (the "My videos" list is in test_videos_api.py) ─────────────────────────

def _done(store, render_id, tmp_path):
  video = tmp_path / "final.mp4"
  video.write_bytes(b"0123456789")
  store.renders[render_id].update(status="done", output_path=str(video), duration_seconds=12.5, width=1080,
                                  height=1920, title="Titre", description="Desc", credits=[{"channel": "C", "url": "u"}])


@pytest.fixture
def media_users(monkeypatch):
  """The accounts the tokens point to (reloaded on every read, as in production)."""
  from jose import jwt
  from app import media_tokens
  users = {"u1": {"id": "u1", "token_version": 0, "is_admin": False}, "u2": {"id": "u2", "token_version": 0, "is_admin": False}}

  async def load_user(token):
    try:
      return users.get(jwt.get_unverified_claims(token).get("sub"))
    except Exception:     # unreadable token: no account (like media_tokens.load_token_user)
      return None
  monkeypatch.setattr(media_tokens, "load_token_user", load_user)
  return users


def test_video_file_by_signed_url_supports_range_and_is_bound_to_user_and_resource(env, tmp_path, monkeypatch, media_users):
  from app import media_tokens
  store, state, client = env
  r1 = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  r2 = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  _done(store, r1, tmp_path)
  _done(store, r2, tmp_path)
  touched = []
  monkeypatch.setattr("app.routers.montage_renders.retention.touch_render_download", lambda rid: touched.append(rid) or _async(None)())

  token, _ = media_tokens.create_media_token("u1", media_tokens.KIND_RENDER_FILE, r1, 1, 0)
  app.dependency_overrides.clear()
  anonymous = TestClient(app)                       # no Authorization header: like a <video src>
  part = anonymous.get(f"/montage/videos/{r1}/file?token={token}", headers={"Range": "bytes=2-5"})
  assert part.status_code == 206 and part.content == b"2345" and touched == [r1]
  assert part.headers["content-disposition"].startswith("inline")
  assert anonymous.get(f"/montage/videos/{r1}/file?token={token}&download=1").headers["content-disposition"].startswith("attachment")

  assert anonymous.get(f"/montage/videos/{r2}/file?token={token}").status_code == 403           # r1's token
  stranger, _ = media_tokens.create_media_token("u2", media_tokens.KIND_RENDER_FILE, r1, 1, 0)
  assert anonymous.get(f"/montage/videos/{r1}/file?token={stranger}").status_code == 403        # r1 belongs to u1
  expired, _ = media_tokens.create_media_token("u1", media_tokens.KIND_RENDER_FILE, r1, -1, 0)
  assert anonymous.get(f"/montage/videos/{r1}/file?token={expired}").status_code == 403
  assert anonymous.get(f"/montage/videos/{r1}/file?token=faux").status_code == 403
  thumbnail_token, _ = media_tokens.create_media_token("u1", media_tokens.KIND_RENDER_THUMBNAIL, r1, 1, 0)
  assert anonymous.get(f"/montage/videos/{r1}/file?token={thumbnail_token}").status_code == 403  # a thumbnail token does not read the video
  assert anonymous.get(f"/montage/videos/{r1}/file").status_code == 401                          # neither a media token nor a JWT


def test_the_old_stateless_share_link_is_no_longer_accepted(env, tmp_path, media_users):
  """The old 48-hour signed link could not be revoked: it opens nothing any more (sharing is /videos/{id}/share)."""
  from jose import jwt
  from app.config import JWT_SECRET
  store, _, client = env
  render_id = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  _done(store, render_id, tmp_path)
  legacy = jwt.encode({"job_id": render_id, "type": "dl"}, JWT_SECRET, algorithm="HS256")
  app.dependency_overrides.clear()
  assert TestClient(app).get(f"/montage/videos/{render_id}/file?token={legacy}").status_code == 403
  assert client.get(f"/montage/videos/{render_id}/share-link").status_code in (404, 405)


def test_thumbnail_by_signed_url_only_with_its_own_kind_of_token(env, tmp_path, media_users):
  from app import media_tokens
  store, _, client = env
  render_id = client.post("/montage/renders", json={"scene": _moment_scene()}).json()["id"]
  _done(store, render_id, tmp_path)
  jpeg = tmp_path / "thumbnail.jpg"
  jpeg.write_bytes(b"\xff\xd8\xff")
  store.renders[render_id]["thumbnail_path"] = str(jpeg)
  signed = media_tokens.MediaSigner.create({"id": "u1", "token_version": 0}, 1).render_thumbnail(render_id)
  app.dependency_overrides.clear()
  anonymous = TestClient(app)
  ok = anonymous.get(signed)
  assert ok.status_code == 200 and ok.headers["content-type"] == "image/jpeg"
  video_token, _ = media_tokens.create_media_token("u1", media_tokens.KIND_RENDER_FILE, render_id, 1, 0)
  assert anonymous.get(f"/montage/videos/{render_id}/thumbnail?token={video_token}").status_code == 403


# ── Visibility: never a cost or a token for a non-admin ──────────────────────
# A "poisoned" row (cost/token columns plus marker values) is injected into the store: if a view leaks
# a raw column, the marker shows up in the response and the test fails.

POISON = {"cost_estimate": 987654.321, "translate_cost": 987654.322, "gemini_input_tokens": 987655,
          "output_tokens": 987656, "thinking_tokens": 987657, "price_per_token": 987658}
FORBIDDEN_KEY_PARTS = ("cost", "token", "price", "cout", "coût")


def _keys(payload):
  if isinstance(payload, dict):
    for key, value in payload.items():
      yield str(key)
      yield from _keys(value)
  elif isinstance(payload, list):
    for item in payload:
      yield from _keys(item)


def _assert_clean(payload) -> None:
  """No cost/token key and no poison marker value, however deeply nested."""
  leaked_keys = [k for k in _keys(payload) if any(part in k.lower() for part in FORBIDDEN_KEY_PARTS)]
  assert not leaked_keys, f"clés de coût/jeton exposées : {leaked_keys}"
  dumped = json.dumps(payload, default=str)
  assert not [v for v in POISON.values() if str(v) in dumped], "une valeur de coût/jeton fuit"


def _poison_store(store) -> None:
  for table in (store.renders, store.batches, store.scenes, store.presets):
    for row in table.values():
      row.update(POISON)
  for crop in store.crops:
    crop.update(POISON)


def _launched(client, store, **render_fields):
  """A render launched by USER (plus poisoned rows); `render_fields` adapts it (e.g. finished)."""
  render = client.post("/montage/renders", json={"scene": _moment_scene()}).json()
  store.renders[render["id"]].update(render_fields)
  _poison_store(store)
  return render


def test_batches_never_expose_cost_or_tokens_to_a_non_admin(env):
  store, state, client = env
  created = client.post("/montage/batches", json={"source_id": SOURCE_ID, "title": "Lot", "items": [
    {"moment_id": MOMENT_ID, "scene": _moment_scene()}, {"moment_id": MOMENT_ID, "scene": _moment_scene()},
  ]})
  assert created.status_code == 201
  _poison_store(store)
  _assert_clean(created.json())
  fetched = client.get(f"/montage/batches/{created.json()['id']}")
  assert fetched.status_code == 200 and len(fetched.json()["renders"]) == 2
  _assert_clean(fetched.json())
  # a batch finished in failure (error message included) stays clean too
  for render in store.renders.values():
    render.update(status="failed", error="Échec", error_code="RENDER_FAILED")
  _assert_clean(client.get(f"/montage/batches/{created.json()['id']}").json())


def test_scenes_never_expose_cost_or_tokens_to_a_non_admin(env):
  store, state, client = env
  render = _launched(client, store)
  store.renders[render["id"]].update(status="failed")
  retried = client.post(f"/montage/renders/{render['id']}/retry", json={"scene": _moment_scene()}).json()
  _poison_store(store)
  response = client.get(f"/montage/scenes/{retried['scene_id']}")
  assert response.status_code == 200 and len(response.json()["versions"]) == 2
  _assert_clean(response.json())


def test_user_presets_never_expose_cost_or_tokens_to_a_non_admin(env):
  store, _, client = env
  created = client.post("/montage/user-presets", json={"name": "Mon style", "scene": _moment_scene()})
  assert created.status_code == 201
  _assert_clean(created.json())
  _poison_store(store)
  listing = client.get("/montage/user-presets")
  assert listing.status_code == 200 and len(listing.json()) == 1
  _assert_clean(listing.json())
  _assert_clean(client.get(f"/montage/user-presets/{created.json()['id']}").json())


def test_channel_crops_never_expose_cost_or_tokens_to_a_non_admin(env):
  store, _, client = env
  _launched(client, store)
  response = client.get(f"/montage/channel-crops?moment_id={MOMENT_ID}")
  assert response.status_code == 200 and response.json()["slots"]
  _assert_clean(response.json())


def test_tracking_stream_never_exposes_cost_or_tokens_to_a_non_admin(env, tmp_path):
  store, state, client = env
  render = _launched(client, store)
  _done(store, render["id"], tmp_path)
  _poison_store(store)
  state["task"] = {"status": "succeeded", "attempt": 1, "max_attempts": 3, "error_kind": None, "error": None, **POISON}
  response = client.get(f"/tracking/render/{render['id']}/stream")
  assert response.status_code == 200
  events = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]
  assert events and events[-1]["status"] == "done" and events[-1]["data"]["video"]
  for event in events:
    _assert_clean(event)
    assert "task" not in event["data"] and "user_id" not in event["data"]  # technical details: admin only
  _assert_clean(client.get(f"/tracking/render/{render['id']}").json())
