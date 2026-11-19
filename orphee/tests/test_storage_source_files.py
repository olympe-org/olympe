"""Fichiers d'une source (proxy 720p, audio) : lecteur avec accès enregistré,
« préparation de la vidéo » après expiration, restauration via la file sans
aucun appel payant, suivi dédié. Base, file et réseau simulés."""
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jose import jwt

from app import admin_settings, clipper_store, clipper_task_handler as handler, media_tokens, task_queue
from app.config import JWT_SECRET
from app.auth import require_auth
from app.routers import clipper as clipper_router, tracking
from app.services import clipper_pipeline, ffmpeg, source_restore
from app.services.clipper_errors import ClipperError
from app.storage import fsops, paths, retention

ME = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
USER = {"id": ME, "username": "me", "is_admin": False, "features": ["clipper"], "token_version": 0}


def _async(value):
  async def f(*a, **kw):
    return value
  return f


def _source(**overrides):
  return {
    "id": "s1", "source_id": "s1", "user_id": ME, "status": "analyzed", "title": "Ma vidéo", "platform": "youtube",
    "url": "https://youtu.be/abc", "source_webpage_url": "https://www.youtube.com/watch?v=abc",
    "purged_at": None, "restore_requested_at": None, "proxy_path": None,
    "requested_start_seconds": 10.0, "requested_end_seconds": 70.0, "audio_language_used": "fr",
    "updated_at": "2026-01-01T00:00:00Z", **overrides,
  }


@pytest.fixture
def api(monkeypatch):
  state = {"source": _source(), "enqueued": [], "task": None, "request_restore_wins": True, "cleared": []}
  app = FastAPI()
  app.include_router(clipper_router.router, prefix="/clipper")
  app.include_router(tracking.router, prefix="/tracking")
  app.dependency_overrides[require_auth] = lambda: USER

  monkeypatch.setattr(admin_settings, "get_effective", lambda key, fallback, as_of=None: _async(fallback)())
  monkeypatch.setattr(media_tokens, "fetch_one", _async({"id": ME, "token_version": 0, "is_admin": False}))
  monkeypatch.setattr(clipper_store, "get_source", lambda sid: None)
  monkeypatch.setattr(clipper_store, "db_get_source", lambda sid: _async(dict(state["source"]))())
  monkeypatch.setattr(clipper_store, "db_get_source_json_safe", lambda sid: _async(dict(state["source"]))())
  monkeypatch.setattr(clipper_store, "db_get_moments", _async([]))
  monkeypatch.setattr(clipper_store, "db_get_rejected_moments", _async([]))
  monkeypatch.setattr(retention, "request_restore", lambda sid: _async(state["request_restore_wins"])())
  monkeypatch.setattr(retention, "clear_restore_request", lambda sid: state["cleared"].append(sid) or _async(None)())

  async def enqueue(**kw):
    state["enqueued"].append(kw)
    return "task-1"
  monkeypatch.setattr(task_queue, "enqueue_task", enqueue)
  monkeypatch.setattr(task_queue, "get_latest_task_for_entity", lambda *a: _async(state["task"])())
  return state, TestClient(app)


# ── Lecteur : GET /clipper/sources/{id}/proxy ───────────────────────────────

def _signed(client, source_id="s1"):
  response = client.post(f"/clipper/sources/{source_id}/proxy-url")
  assert response.status_code == 200
  return response.json()


def test_proxy_is_streamed_with_range_support_and_counts_as_an_access(api, storage_base, touched):
  state, client = api
  proxy = paths.proxy_path("s1")
  os.makedirs(os.path.dirname(proxy))
  open(proxy, "wb").write(bytes(range(256)) * 40)
  state["source"] = _source(proxy_path=proxy)
  url = _signed(client)["url"]

  full = client.get(url)
  part = client.get(url, headers={"Range": "bytes=0-99"})

  assert full.status_code == 200 and len(full.content) == 10240
  assert part.status_code == 206 and len(part.content) == 100 and part.headers["content-range"] == "bytes 0-99/10240"
  assert touched["sources"] == ["s1", "s1"]  # chaque lecture repousse l'expiration


def test_signed_url_needs_no_authorization_header_and_has_a_configurable_lifetime(api, monkeypatch):
  from datetime import datetime, timedelta, timezone
  state, client = api
  signed = _signed(client)
  expires = datetime.fromisoformat(signed["expires_at"])
  assert signed["url"].startswith("/clipper/sources/s1/proxy?token=")
  assert timedelta(hours=5.9) < expires - datetime.now(timezone.utc) < timedelta(hours=6.1)   # défaut : 6 h

  async def two_hours(key, fallback, as_of=None):
    return 2 if key == "storage_media_url_ttl_hours" else fallback
  monkeypatch.setattr(admin_settings, "get_effective", two_hours)
  expires = datetime.fromisoformat(_signed(client)["expires_at"])
  assert timedelta(hours=1.9) < expires - datetime.now(timezone.utc) < timedelta(hours=2.1)


def test_an_expired_token_is_refused(api):
  state, client = api
  token, _ = media_tokens.create_media_token(ME, media_tokens.KIND_SOURCE_PROXY, "s1", -1)
  assert client.get(f"/clipper/sources/s1/proxy?token={token}").status_code == 403


def test_a_token_of_another_user_is_refused(api, monkeypatch):
  state, client = api
  monkeypatch.setattr(media_tokens, "fetch_one", _async({"id": OTHER, "token_version": 0, "is_admin": False}))
  stranger, _ = media_tokens.create_media_token(OTHER, media_tokens.KIND_SOURCE_PROXY, "s1", 1)
  assert client.get(f"/clipper/sources/s1/proxy?token={stranger}").status_code == 403   # la source est à ME


def test_a_token_of_another_resource_or_usage_is_refused(api):
  state, client = api
  other_source, _ = media_tokens.create_media_token(ME, media_tokens.KIND_SOURCE_PROXY, "s2", 1)
  render_token, _ = media_tokens.create_media_token(ME, media_tokens.KIND_RENDER_FILE, "s1", 1)
  session_jwt = jwt.encode({"sub": ME, "tv": 0, "exp": 9999999999}, JWT_SECRET, algorithm="HS256")
  for bad in (other_source, render_token, session_jwt, "garbage"):
    assert client.get(f"/clipper/sources/s1/proxy?token={bad}").status_code == 403
  assert client.get("/clipper/sources/s1/proxy").status_code == 422   # sans jeton


def test_a_token_is_dead_after_the_session_is_revoked(api, monkeypatch):
  state, client = api
  token = _signed(client)["url"].split("token=")[1]
  monkeypatch.setattr(media_tokens, "fetch_one", _async({"id": ME, "token_version": 1, "is_admin": False}))
  assert client.get(f"/clipper/sources/s1/proxy?token={token}").status_code == 403


def test_proxy_of_an_expired_source_answers_409_with_the_prepare_action(api, touched):
  state, client = api
  state["source"] = _source(purged_at="2026-01-02T00:00:00Z")
  response = client.get(_signed(client)["url"])
  detail = response.json()["detail"]
  assert response.status_code == 409 and detail["code"] == "SOURCE_FILES_EXPIRED" and detail["files_state"] == "expired"
  assert "/prepare" in detail["action"]


def test_signed_url_of_another_account_s_source_is_a_404(api):
  state, client = api
  state["source"] = _source(user_id=OTHER)
  assert client.post("/clipper/sources/s1/proxy-url").status_code == 404


# ── Préparation : POST /clipper/sources/{id}/prepare ────────────────────────

def test_prepare_when_the_files_are_there_does_nothing(api):
  state, client = api
  response = client.post("/clipper/sources/s1/prepare")
  assert response.status_code == 202 and response.json()["files_state"] == "ready" and state["enqueued"] == []


def test_prepare_an_expired_source_enqueues_one_restore_task(api):
  state, client = api
  state["source"] = _source(purged_at="2026-01-02T00:00:00Z")
  response = client.post("/clipper/sources/s1/prepare")
  body = response.json()
  assert response.status_code == 202 and body["files_state"] == "preparing" and body["files_message"] == "Préparation de la vidéo..."
  task = state["enqueued"][0]
  assert (task["task_type"], task["payload"], task["related_entity_id"]) == ("clipper_source_restore", {"source_id": "s1"}, "s1")


def test_a_second_prepare_while_preparing_does_not_enqueue_again(api):
  state, client = api
  state["source"] = _source(purged_at="x", restore_requested_at="y")
  state["task"] = {"id": "task-0", "status": "running"}
  body = client.post("/clipper/sources/s1/prepare").json()
  assert body["files_state"] == "preparing" and body["task_id"] == "task-0" and state["enqueued"] == []


def test_concurrent_prepares_enqueue_a_single_task(api):
  state, client = api
  state["source"] = _source(purged_at="x")
  state["request_restore_wins"] = False  # une autre requête a déjà posé la demande
  assert client.post("/clipper/sources/s1/prepare").json()["files_state"] == "preparing"
  assert state["enqueued"] == []


def test_a_stale_request_without_a_live_task_is_redone(api):
  """Demande restée sans tâche vivante (tâche échouée/annulée) : l'utilisateur
  ne reste jamais bloqué sur « préparation » éternelle."""
  state, client = api
  state["source"] = _source(purged_at="x", restore_requested_at="y")
  state["task"] = {"id": "task-0", "status": "failed"}
  client.post("/clipper/sources/s1/prepare")
  assert state["cleared"] == ["s1"] and len(state["enqueued"]) == 1


def test_prepare_refuses_while_the_analysis_runs(api):
  state, client = api
  state["source"] = _source(status="analyzing", purged_at=None)
  assert client.post("/clipper/sources/s1/prepare").status_code == 409


def test_prepare_of_another_account_is_a_404(api):
  state, client = api
  state["source"] = _source(user_id=OTHER, purged_at="x")
  assert client.post("/clipper/sources/s1/prepare").status_code == 404 and state["enqueued"] == []


# ── Ce que le front affiche ─────────────────────────────────────────────────

@pytest.mark.parametrize("fields,expected", [
  ({}, ("ready", True, None)),
  ({"purged_at": "x"}, ("expired", False, "La vidéo n'est plus gardée sur le serveur")),
  ({"purged_at": "x", "restore_requested_at": "y"}, ("preparing", False, "Préparation de la vidéo...")),
])
def test_source_view_exposes_the_files_state(api, fields, expected):
  state, client = api
  state["source"] = _source(**fields)
  body = client.get("/clipper/sources/s1").json()
  state_name, available, message = expected
  assert (body["files_state"], body["files_available"]) == (state_name, available)
  assert (message is None and body["files_message"] is None) or body["files_message"].startswith(message)


def test_reading_the_source_counts_as_an_access(api, touched):
  state, client = api
  client.get("/clipper/sources/s1")
  client.get("/clipper/history/s1")
  assert touched["sources"] == ["s1", "s1"]


def test_tracking_reports_the_preparation_then_ready(api):
  state, client = api
  state["source"] = _source(purged_at="x", restore_requested_at="y")
  body = client.get("/tracking/source_files/s1").json()
  assert (body["status"], body["phase"], body["message"]) == ("running", "preparing", "Préparation de la vidéo...")
  state["source"] = _source(proxy_path="/p.mp4")
  body = client.get("/tracking/source_files/s1").json()
  assert (body["status"], body["data"]["proxy_ready"]) == ("done", True)


def test_tracking_of_expired_files_with_no_request_ends_instead_of_waiting_forever(api):
  state, client = api
  state["source"] = _source(purged_at="x")
  body = client.get("/tracking/source_files/s1").json()
  assert body["status"] == "failed" and body["error"]["code"] == "SOURCE_FILES_EXPIRED"


def test_tracking_hides_other_accounts(api):
  state, client = api
  state["source"] = _source(user_id=OTHER)
  assert client.get("/tracking/source_files/s1").status_code == 404


# ── Restauration (worker) ───────────────────────────────────────────────────

@pytest.fixture
def restore(monkeypatch):
  calls = {"download": [], "audio": [], "marked": [], "cleared": []}
  monkeypatch.setattr(clipper_store, "db_get_source", lambda sid: _async(_source(purged_at="x"))())

  async def download(source_id, url, platform, start, end, audio_language, work_dir, proxy_output):
    calls["download"].append((url, platform, start, end, audio_language, os.path.basename(work_dir)))
    os.makedirs(os.path.dirname(proxy_output), exist_ok=True)
    open(proxy_output, "wb").write(b"video")
  monkeypatch.setattr(clipper_pipeline, "download_proxy_720p", download)
  monkeypatch.setattr(ffmpeg, "ensure_valid_media", _async(None))

  async def audio(source_id, source, output):
    calls["audio"].append((source, output))
    open(output, "wb").write(b"audio")
  monkeypatch.setattr(ffmpeg, "extract_audio_mono", audio)
  monkeypatch.setattr(retention, "mark_source_files_restored", lambda *a: calls["marked"].append(a) or _async(None)())
  monkeypatch.setattr(retention, "clear_restore_request", lambda sid: calls["cleared"].append(sid) or _async(None)())
  monkeypatch.setattr(fsops, "_log", lambda m: None)
  return calls


async def test_restore_redownloads_the_proxy_and_the_audio_and_marks_the_row(restore):
  lease = task_queue.TaskLease("t1", "w", 1)
  await source_restore.restore_source_files("s1", lease)
  assert restore["download"] == [("https://www.youtube.com/watch?v=abc", "youtube", 10.0, 70.0, "fr", "t1")]
  assert restore["audio"] == [(paths.proxy_path("s1"), paths.audio_path("s1"))]   # l'audio vient du proxy : aucun 2e téléchargement
  assert restore["marked"] == [("s1", paths.proxy_path("s1"), paths.audio_path("s1"))]
  assert not os.path.exists(paths.tmp_dir("t1"))                                  # dossier temporaire nettoyé


async def test_restore_makes_no_paid_call_and_touches_neither_gemini_nor_whisper(restore, monkeypatch):
  from app.services import gemini_clipper, transcribe
  monkeypatch.setattr(gemini_clipper, "detect_contents", lambda *a, **kw: pytest.fail("Gemini rappelé"))
  monkeypatch.setattr(transcribe, "transcribe_words", lambda *a, **kw: pytest.fail("Whisper rappelé"))
  await source_restore.restore_source_files("s1", task_queue.TaskLease("t1", "w", 1))


async def test_restore_never_changes_the_analysis_status(restore, monkeypatch):
  monkeypatch.setattr(clipper_store, "update_source", lambda *a, **kw: pytest.fail("statut de la source modifié"))
  await source_restore.restore_source_files("s1", task_queue.TaskLease("t1", "w", 1))


async def test_restore_is_a_no_op_when_the_files_are_already_back(restore, monkeypatch):
  proxy = paths.proxy_path("s1")
  os.makedirs(os.path.dirname(proxy))
  open(proxy, "wb").write(b"video")
  monkeypatch.setattr(clipper_store, "db_get_source", lambda sid: _async(_source(purged_at=None))())
  await source_restore.restore_source_files("s1", task_queue.TaskLease("t1", "w", 1))
  assert restore["download"] == []


async def test_restore_waits_when_the_pi_circuit_is_open(restore, monkeypatch):
  monkeypatch.setattr(source_restore, "YTDLP_PROXY_PLATFORMS", {"youtube"})
  monkeypatch.setattr(task_queue, "circuit_breaker_may_proceed", _async(False))
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await source_restore.restore_source_files("s1", task_queue.TaskLease("t1", "w", 1))
  assert restore["download"] == []


async def test_restore_failure_cleans_its_temporary_folder(restore, monkeypatch):
  async def boom(*a, **kw):
    os.makedirs(paths.tmp_dir("t1"), exist_ok=True)
    raise ClipperError("PLATFORM_BLOCKED", "bloquée")
  monkeypatch.setattr(clipper_pipeline, "download_proxy_720p", boom)
  with pytest.raises(ClipperError):
    await source_restore.restore_source_files("s1", task_queue.TaskLease("t1", "w", 1))
  assert not os.path.exists(paths.tmp_dir("t1")) and restore["marked"] == []


async def test_handler_clears_the_request_when_the_restore_fails_for_good(restore, monkeypatch):
  async def boom(*a, **kw):
    raise ClipperError("SOURCE_PRIVATE", "privée")
  monkeypatch.setattr(handler, "restore_source_files", boom)
  monkeypatch.setattr(task_queue, "resource_slot", _noop_slot)
  with pytest.raises(task_queue.TaskBusinessFailure):
    await handler.handle_clipper_restore(
      {"payload": {"source_id": "s1"}, "attempt": 1, "max_attempts": 3}, task_queue.TaskLease("t1", "w", 1))
  assert restore["cleared"] == ["s1"]                       # erreur permanente : « préparation » ne reste pas bloquée


async def test_handler_keeps_the_request_on_a_transient_failure_with_attempts_left(restore, monkeypatch):
  async def boom(*a, **kw):
    raise ClipperError("PLATFORM_BLOCKED", "bloquée")
  monkeypatch.setattr(handler, "restore_source_files", boom)
  monkeypatch.setattr(task_queue, "resource_slot", _noop_slot)
  with pytest.raises(task_queue.TaskBusinessFailure):
    await handler.handle_clipper_restore(
      {"payload": {"source_id": "s1"}, "attempt": 1, "max_attempts": 3}, task_queue.TaskLease("t1", "w", 1))
  assert restore["cleared"] == []


def test_the_restore_handler_is_registered_with_the_worker():
  assert handler.TASK_HANDLERS[handler.RESTORE_TASK_TYPE] is handler.handle_clipper_restore


from contextlib import asynccontextmanager  # noqa: E402


@asynccontextmanager
async def _noop_slot(*a, **kw):
  yield
