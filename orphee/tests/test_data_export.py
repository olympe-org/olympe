"""The automatic data archive: content, secrets, isolation (A, B, admin), expiry, deletion, disk.

Real database (migrations up to 91); mails are captured; the worker's handler is called directly."""
import errno
import io
import json
import os
import re
import uuid
import zipfile

import pytest

from app import auth, config, media_tokens, task_queue
from app.account import emails, export, export_builder
from app.account.export_inventory import EXCLUDED, INCLUDED, NOT_ACCOUNT, TABLES
from app.storage import cleaner, fsops, paths, reservations
from app.worker import TASK_HANDLERS
from conftest import db_execute
from test_access_isolation import _insert, world  # noqa: F401 (three real accounts with belongings)

REAL_RESERVATION = reservations.reservation           # conftest replaces it for the other tests
PASSWORD = "mot-de-passe-solide"


async def test_every_table_of_the_database_is_classified():
  try:
    rows = await db_execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")
  except Exception:
    pytest.skip("Pas de PostgreSQL réel.")
  tables = {r["table_name"] for r in rows}
  assert not sorted(tables - set(TABLES)), f"Table(s) à classer dans account/export_inventory.py : {sorted(tables - set(TABLES))}"
  assert not sorted(set(TABLES) - tables), "L'inventaire cite des tables absentes de la base"
  assert all(state in (INCLUDED, EXCLUDED, NOT_ACCOUNT) and why for state, why in TABLES.values())
  linked = await db_execute(
    "SELECT DISTINCT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name IN ('user_id', 'admin_user_id')")
  assert all(TABLES[r["table_name"]][0] != NOT_ACCOUNT for r in linked)


def test_every_included_table_is_really_read_by_the_builder():
  with open(export_builder.__file__, encoding="utf-8") as handle:
    code = handle.read()
  from app.account import stats
  missing = [name for name, (state, _) in TABLES.items() if state == INCLUDED and not re.search(rf"\b{name}\b", code)]
  assert not missing, f"Annoncées incluses mais jamais lues : {missing}"
  excluded = [name for name, (state, _) in TABLES.items() if state != INCLUDED and re.search(rf"(FROM|JOIN) {name}\b", code)]
  assert not excluded, f"Exclues mais lues : {excluded}"
  assert stats


@pytest.mark.parametrize("address", [
  "https://orphee.olympe.center/jobs/1/download?token=abc", "https://cdn.example/v.mp4",
  "https://p16.tiktokcdn.com/obj/x?x-signature=1&x-expires=2&signature=zz", "https://s3.example/o?X-Amz-Signature=1",
  "https://user:pw@example.com/page", "https://vexia.studio/v/AbCdEf123", "https://img.youtube.com/vi/x/hq.jpg"])
def test_addresses_that_open_a_file_are_removed(address):
  assert export_builder.clean_text(f"voir {address} ici") == f"voir {export_builder.REMOVED} ici"


@pytest.mark.parametrize("address", [
  "https://www.youtube.com/watch?v=TN-BEhqjSwY", "https://youtu.be/abc?t=42", "https://www.twitch.tv/videos/123",
  "https://www.tiktok.com/@moi/video/7", "https://youtube.com/v/abc", "https://vexia.studio/library/9"])
def test_original_links_are_kept(address):
  assert export_builder.clean_text(address) == address


def test_tokens_and_forbidden_keys_never_survive_free_json():
  token, _ = media_tokens.create_media_token("u", "job_file", "r", 1, 0)
  cleaned = export_builder.clean({"a": [{"thumbnail_url": "x", "share_token": "y", "note": f"jeton {token}",
                                         "lien": "/montage/videos/1/file?token=abc", "page": "/shared/SECRET123"}]})
  assert cleaned == {"a": [{"note": "jeton [retiré]", "lien": export_builder.REMOVED, "page": export_builder.REMOVED}]}


# ── The archive of A, with traps ─────────────────────────────────────────────

CANARIES = ("EMPREINTE-SECRETE", "JETON-DE-PARTAGE-SECRET", "VIGNETTE-SIGNEE", "CHEMIN-INTERNE", "ERREUR-BRUTE",
            "NOTE-INTERNE", "SIGNATURE-SECRETE", "MOTIF-ADMIN", "HASH-DE-LIEN", "REPONSE-IA", "987.654321")


@pytest.fixture
async def trapped(world, monkeypatch):  # noqa: F811
  from app.auth import hash_password
  sent = []

  async def capture(to, mail):
    sent.append({"to": to, "subject": mail.subject, "html": mail.html})

  monkeypatch.setattr(emails, "_send", capture)
  a, ids = world["a"], world["A"]
  user = a["id"]
  await db_execute("UPDATE orphee_users SET password_hash = %s WHERE id = %s", (hash_password(PASSWORD), user))
  (me,) = await db_execute("SELECT username, email FROM orphee_users WHERE id = %s", (user,))
  await db_execute("UPDATE orphee_projects SET states = %s WHERE id = %s", (json.dumps({"source": {
    "thumbnail_url": "https://x.example/VIGNETTE-SIGNEE.png",
    "preview": "https://cdn.example/SIGNATURE-SECRETE?signature=1",
    "kept": "https://www.youtube.com/watch?v=LIEN-ORIGINAL"}}), ids["project"]))
  await db_execute("INSERT INTO orphee_video_shares (token, video_kind, video_id, user_id, duration) VALUES "
                   "(%s, 'render', %s, %s, '48h')", (f"JETON-DE-PARTAGE-SECRET-{uuid.uuid4().hex}", ids["render"], user))
  await db_execute("UPDATE orphee_clipper_sources SET error = 'ERREUR-BRUTE /storage/CHEMIN-INTERNE', cost_estimate = 987.654321, "
                   "gemini_raw_text = 'REPONSE-IA', transcript_words = %s, raw_path = '/storage/CHEMIN-INTERNE' WHERE id = %s",
                   (json.dumps([{"word": "MOT-TRANSCRIT", "start": 0, "end": 1}]), ids["source"]))
  await db_execute("UPDATE orphee_clipper_moments SET reason = 'NOTE-INTERNE', verify_what_happens = 'NOTE-INTERNE' WHERE id = %s",
                   (ids["moment"],))
  await db_execute("INSERT INTO orphee_clipper_credit_adjustments (user_id, delta, reason, granted_by) VALUES (%s, 3, 'MOTIF-ADMIN', %s)",
                   (user, world["admin"]["id"]))
  await db_execute("INSERT INTO orphee_account_tokens (user_id, kind, token_hash, expires_at) VALUES (%s, 'password_reset', %s, now())",
                   (user, f"HASH-DE-LIEN-{uuid.uuid4().hex}"))
  await db_execute("INSERT INTO orphee_access_requests (email, link) VALUES (upper(%s), 'https://youtube.com/@MA-CHAINE')", (me["email"],))
  removed = await _insert("orphee_jobs", user_id=user, title="VIDEO-RETIREE", status="done", file_state="deleted",
                          source_url="https://youtu.be/retiree", removed_at="2026-11-27T10:00:00+00:00")
  gone = await _insert("orphee_jobs", user_id=user, title="VIDEO-EXPIREE", status="done", file_state="expired",
                       source_url="https://youtu.be/expiree")
  yield {**world, "mails": sent, "username": me["username"], "email": me["email"], "removed": removed, "gone": gone}
  await db_execute("DELETE FROM orphee_access_requests WHERE lower(email) = lower(%s)", (me["email"],))
  for account in ("a", "b", "admin"):
    await db_execute("DELETE FROM orphee_data_export_events WHERE user_id = %s", (world[account]["id"],))


def _ask(t, who="a", password=PASSWORD):
  return t["client"].post("/me/data-export", headers=t[who]["headers"], json={"password": password})


async def _work(export_id, attempt=1):
  """What the worker does for this request."""
  (task,) = await db_execute("SELECT * FROM orphee_tasks WHERE related_entity_type = 'data_export' AND related_entity_id::text = %s",
                             (export_id,))
  task["attempt"] = attempt
  await TASK_HANDLERS[task["task_type"]](task, task_queue.TaskLease(str(task["id"]), "w", 1))
  await db_execute("UPDATE orphee_tasks SET status = 'done' WHERE id = %s", (str(task["id"]),))


async def _ready(t):
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  answer = _ask(t)
  assert answer.status_code == 202, answer.text
  export_id = answer.json()["request"]["id"]
  await _work(export_id)
  return export_id


def _download(t):
  url = t["client"].post("/me/data-export/download-url", headers=t["a"]["headers"]).json()["url"]
  answer = t["client"].get(url)                                  # the address alone, no header
  assert answer.status_code == 200, answer.text
  return url, zipfile.ZipFile(io.BytesIO(answer.content)), answer


async def test_the_archive_holds_the_accounts_data_and_none_of_the_traps(trapped):
  t = trapped
  await _ready(t)
  _, archive, answer = _download(t)
  assert answer.headers["content-type"] == "application/zip" and answer.headers["cache-control"] == "no-store"
  assert answer.headers["content-disposition"].startswith("attachment")
  assert archive.testzip() is None
  names = set(archive.namelist())
  assert {"LISEZ-MOI.txt", "profil.json", "preferences.json", "appareils.json", "projets.json", "analyses.json",
          "scenes.json", "rendus.json", "telechargements.json", "bibliotheque.json", "bibliotheque.csv", "partages.json",
          "credits.json", "statistiques.json", "demandes.json", "transcriptions/extraits.json",
          f"transcriptions/analyse-{t['A']['source']}.json"} <= names
  assert all(n.endswith((".json", ".csv", ".txt")) for n in names)          # no media file
  content = {n: archive.read(n).decode("utf-8-sig") for n in names}
  for name, text in content.items():
    if name.endswith(".json"):
      json.loads(text)
  everything = "\n".join(content.values())
  for canary in CANARIES:
    assert canary not in everything, f"fuite : {canary}"
  (user_row,) = await db_execute("SELECT password_hash FROM orphee_users WHERE id = %s", (t["a"]["id"],))
  assert user_row["password_hash"] not in everything and not re.search(r"eyJ[A-Za-z0-9_-]{8,}\.", everything)
  assert "token=" not in everything and "/thumbnail" not in everything
  # nothing of anybody else
  for other in ("BEE-", "BOSS-", t["b"]["id"], t["admin"]["id"]):
    assert other not in everything, f"donnée d'un autre compte : {other}"
  # and what must be there
  for expected in ("SECRETA-analyse", "SECRETA-moment", "SECRETA-projet", "SECRETA-passage", "SECRETA-rendu",
                   "SECRETA-telechargement", "SECRETA-preset", "SECRETA-scene", "MOT-TRANSCRIT", "LIEN-ORIGINAL",
                   "https://youtu.be/SECRETA", "MA-CHAINE", t["email"]):
    assert expected in everything, f"manque : {expected}"
  library = {v["id"]: v for v in json.loads(content["bibliotheque.json"])}
  render = library[t["A"]["render"]]
  assert render["state"] == "disponible" and render["page_url"] == f"{config.APP_URL}/library/{t['A']['render']}"
  assert library[t["removed"]]["state"] == "retirée de la Bibliothèque" and library[t["removed"]]["page_url"] is None
  assert library[t["gone"]]["state"].startswith("retirée (durée") and library[t["gone"]]["page_url"]
  guide = content["LISEZ-MOI.txt"]
  assert "Aucun fichier vidéo, audio ni image" in guide and "ET POURQUOI" in guide
  assert "juriste" not in guide and "orphee_" not in guide and "jobs/{" not in guide      # written for the person
  for name in names - {"LISEZ-MOI.txt"}:                                                   # every file is described
    stem = name.split("/")[0] + "/" if "/" in name else name.rsplit(".", 1)[0]
    assert stem in guide, f"{name} n'est pas décrit"


async def test_the_request_needs_the_password_and_sends_mails_without_a_link_to_the_archive(trapped):
  t = trapped
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  wrong = _ask(t, password="faux")
  assert wrong.json()["detail"]["code"] == "PASSWORD_INCORRECT" and not t["mails"]
  asked = _ask(t).json()["request"]
  assert (asked["status"], asked["size_bytes"], asked["progress"], asked["estimated_size_bytes"]) == ("queued", None, None, None)
  assert _ask(t).json()["detail"]["code"] == "DATA_EXPORT_ALREADY_REQUESTED"
  assert t["client"].post("/me/data-export/download-url", headers=t["a"]["headers"]).json()["detail"]["code"] == "DATA_EXPORT_NOT_READY"
  await _work(asked["id"])
  ready = t["client"].get("/me/data-export", headers=t["a"]["headers"]).json()["request"]
  assert ready["status"] == "ready" and ready["size_bytes"] > 0 and ready["ready_at"] and ready["expires_at"]
  assert [m["to"] for m in t["mails"]] == [t["email"], t["email"]]
  for mail in t["mails"]:
    assert re.findall(r'href="([^"]*)"', mail["html"]) == [config.APP_URL]      # the home page, never the archive
    assert "token" not in mail["html"]
  again = _ask(t)
  assert (again.status_code, again.json()["detail"]["code"]) == (429, "DATA_EXPORT_TOO_SOON") and again.json()["detail"]["retry_at"]
  actions = [r["action"] for r in await db_execute(
    "SELECT action FROM orphee_data_export_events WHERE export_id = %s ORDER BY id", (asked["id"],))]
  assert actions == ["requested", "prepared"]


async def test_requests_are_limited_per_day_and_a_legacy_login_must_sign_in_again(trapped, monkeypatch):
  t = trapped
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  monkeypatch.setattr(config, "DATA_EXPORT_MAX_PER_DAY", 2)
  for _ in range(2):
    export_id = _ask(t).json()["request"]["id"]
    await export._fail(export_id, t["a"]["id"], "EXPORT_FAILED")
  assert _ask(t).json()["detail"]["code"] == "DATA_EXPORT_TOO_SOON"
  old = {"Authorization": f"Bearer {auth.create_token(t['a']['id'], 'a', 0)}"}      # a token without a session
  refused = t["client"].post("/me/data-export", headers=old, json={"password": PASSWORD})
  assert refused.json()["detail"]["code"] == "SESSION_REQUIRED"


async def test_nobody_but_the_owner_sees_or_downloads_it(trapped):
  t = trapped
  export_id = await _ready(t)
  url, _, _ = _download(t)
  for who in ("b", "admin"):
    assert export_id not in t["client"].get("/me/data-export", headers=t[who]["headers"]).text
    mine = t["client"].post("/me/data-export/download-url", headers=t[who]["headers"])
    assert export_id not in mine.text
    assert t["client"].get(f"/me/data-export/{export_id}/file", headers=t[who]["headers"]).status_code == 422   # no token
    forged, _ = media_tokens.create_media_token(t[who]["id"], media_tokens.KIND_DATA_EXPORT, export_id, 1, 0, t[who]["session"])
    assert t["client"].get(f"/me/data-export/{export_id}/file?token={forged}").status_code == 403
    admin_token = media_tokens.MediaSigner.for_admin({"id": t[who]["id"], "token_version": 0, "session_id": t[who]["session"]},
                                                     t["a"]["id"], 5).url(media_tokens.KIND_DATA_EXPORT, export_id, "x")
    assert t["client"].get(f"/me/data-export/{export_id}/file?{admin_token.split('?')[1]}").status_code == 403
  assert not [r for r in t["client"].app.routes if "export" in getattr(r, "path", "") and r.path.startswith("/admin")]
  # the session ends: the address ends
  await db_execute("UPDATE orphee_sessions SET revoked_at = now() WHERE id = %s", (t["a"]["session"],))
  assert t["client"].get(url).status_code == 403


async def test_the_address_is_short_lived(trapped):
  t = trapped
  export_id = await _ready(t)
  url, _, _ = _download(t)
  claims = media_tokens.verify_media_token(url.split("token=")[1], media_tokens.KIND_DATA_EXPORT, export_id)
  from datetime import datetime, timezone
  assert 0 < claims["exp"] - datetime.now(timezone.utc).timestamp() <= config.DATA_EXPORT_URL_TTL_MINUTES * 60 + 5
  assert claims["sid"] == t["a"]["session"]


async def test_it_expires_and_the_file_is_destroyed(trapped):
  t = trapped
  export_id = await _ready(t)
  url, _, _ = _download(t)
  path = paths.export_path(t["a"]["id"], export_id)
  await db_execute("UPDATE orphee_data_exports SET expires_at = now() - interval '1 second' WHERE id = %s", (export_id,))
  await export.cleanup()
  assert not os.path.exists(path)
  assert t["client"].get(url).status_code == 410
  assert t["client"].get("/me/data-export", headers=t["a"]["headers"]).json()["request"]["status"] == "expired"
  assert t["client"].post("/me/data-export/download-url", headers=t["a"]["headers"]).json()["detail"]["code"] == "DATA_EXPORT_EXPIRED"


async def test_deleting_the_account_destroys_the_archive_even_while_one_is_being_made(trapped):
  t = trapped
  export_id = await _ready(t)
  path = paths.export_path(t["a"]["id"], export_id)
  await db_execute("DELETE FROM orphee_tasks WHERE user_id = %s", (t["a"]["id"],))
  await db_execute("UPDATE orphee_data_exports SET ready_at = now() - interval '2 days' WHERE id = %s", (export_id,))
  pending = _ask(t).json()["request"]["id"]                       # queued: must not block the deletion
  gone = t["client"].request("DELETE", "/me/account", headers=t["a"]["headers"], json={"password": PASSWORD})
  assert gone.status_code == 204, gone.text
  assert not os.path.exists(path) and not os.path.exists(os.path.dirname(path))
  await export._prepare(pending, t["a"]["id"], final=True)        # a worker that was about to run
  assert not os.path.exists(paths.export_path(t["a"]["id"], pending))


async def test_a_deletion_during_the_writing_leaves_no_file(trapped, monkeypatch):
  t = trapped
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  export_id = _ask(t).json()["request"]["id"]
  real = export_builder.build

  async def build_then_delete(user_id, path, now=None):
    await real(user_id, path, now)
    await db_execute("DELETE FROM orphee_data_exports WHERE id = %s", (export_id,))

  monkeypatch.setattr(export_builder, "build", build_then_delete)
  await export._prepare(export_id, t["a"]["id"], final=True)
  assert not os.path.exists(paths.export_path(t["a"]["id"], export_id))


async def test_a_restart_resumes_and_a_final_failure_is_visible_and_can_be_asked_again(trapped, monkeypatch):
  t = trapped
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  export_id = _ask(t).json()["request"]["id"]
  await db_execute("UPDATE orphee_data_exports SET status = 'preparing' WHERE id = %s", (export_id,))   # worker killed there
  os.makedirs(os.path.dirname(paths.export_path(t["a"]["id"], export_id)), exist_ok=True)
  open(paths.export_path(t["a"]["id"], export_id) + ".part", "wb").write(b"moitie")
  await export._prepare(export_id, t["a"]["id"], final=False)
  assert t["client"].get("/me/data-export", headers=t["a"]["headers"]).json()["request"]["status"] == "ready"
  assert not os.path.exists(paths.export_path(t["a"]["id"], export_id) + ".part")

  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  export_id = _ask(t).json()["request"]["id"]

  async def disk_full(user_id, path, now=None):
    open(path, "wb").write(b"debut")
    raise OSError(errno.ENOSPC, "No space left on device /storage/CHEMIN-INTERNE")

  monkeypatch.setattr(export_builder, "build", disk_full)
  for final, expected in ((False, "queued"), (True, "failed")):
    with pytest.raises(task_queue.TaskBusinessFailure):
      await export._prepare(export_id, t["a"]["id"], final=final)
    state = t["client"].get("/me/data-export", headers=t["a"]["headers"])
    assert state.json()["request"]["status"] == expected and "CHEMIN-INTERNE" not in state.text
  assert state.json()["request"]["error"]["code"] == "EXPORT_DISK_FULL"
  left = os.listdir(os.path.dirname(paths.export_path(t["a"]["id"], export_id)))
  assert not [name for name in left if name.startswith(export_id)]     # no .zip, no .part of the failed one
  assert _ask(t).status_code == 202                                   # can be asked again


async def test_on_an_almost_full_disk_the_request_waits_then_fails_clearly(trapped, monkeypatch):
  t = trapped
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  export_id = _ask(t).json()["request"]["id"]
  total = 100 * 1024 ** 3
  monkeypatch.setattr(fsops, "disk_usage", lambda *a, **kw: fsops.DiskUsage(total=total, used=total * 9 // 10, free=total // 10))
  monkeypatch.setattr(reservations, "reservation", REAL_RESERVATION)

  async def quiet(state):
    return None

  monkeypatch.setattr(reservations, "_alert_blocked", quiet)
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await _work(export_id)
  assert t["client"].get("/me/data-export", headers=t["a"]["headers"]).json()["request"]["status"] == "queued"
  assert not os.path.exists(paths.export_path(t["a"]["id"], export_id))
  await db_execute("UPDATE orphee_data_exports SET requested_at = now() - interval '25 hours' WHERE id = %s", (export_id,))
  failed = t["client"].get("/me/data-export", headers=t["a"]["headers"]).json()["request"]
  assert (failed["status"], failed["error"]["code"]) == ("failed", "EXPORT_DISK_FULL")


async def test_a_dead_task_never_leaves_a_request_stuck(trapped):
  t = trapped
  await db_execute("DELETE FROM orphee_data_exports WHERE user_id = %s", (t["a"]["id"],))
  export_id = _ask(t).json()["request"]["id"]
  await db_execute("UPDATE orphee_tasks SET status = 'failed' WHERE related_entity_id::text = %s", (export_id,))
  assert t["client"].get("/me/data-export", headers=t["a"]["headers"]).json()["request"]["status"] == "failed"


async def test_an_account_without_any_data_gets_a_complete_empty_archive(db_user, tmp_path):
  path = str(tmp_path / "vide.zip")
  await export_builder.build(str(db_user["id"]), path)
  archive = zipfile.ZipFile(path)
  assert json.loads(archive.read("projets.json")) == [] and json.loads(archive.read("bibliotheque.json")) == []
  assert json.loads(archive.read("profil.json"))["username"] == db_user["username"]
  assert "id" in archive.read("bibliotheque.csv").decode("utf-8-sig") and archive.testzip() is None


async def test_long_histories_are_read_through_a_cursor(db_user, tmp_path):
  await db_execute("INSERT INTO orphee_youtube_search_log (user_id, query_key) SELECT %s, 'q' || g FROM generate_series(1, 5000) g",
                   (str(db_user["id"]),))
  path = str(tmp_path / "long.zip")
  await export_builder.build(str(db_user["id"]), path)
  assert len(json.loads(zipfile.ZipFile(path).read("recherches.json"))) == 5000


async def test_the_cleaner_removes_files_no_request_owns(trapped):
  t = trapped
  stray = paths.export_path(t["a"]["id"], str(uuid.uuid4()))
  os.makedirs(os.path.dirname(stray), exist_ok=True)
  open(stray, "wb").write(b"orpheline")
  await export.cleanup()
  assert not os.path.exists(stray)
  assert cleaner.data_export is export


async def test_old_requests_are_marked_by_the_migration_and_nothing_is_sent(db_user):
  import pathlib

  import psycopg
  from app.config import DATABASE_URL
  folder = pathlib.Path(__file__).resolve().parents[2] / "athena"
  user = str(db_user["id"])

  async def run(sub, suffix):
    script = next((folder / sub).glob(f"91_*{suffix}")).read_text()
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True) as conn:
      await conn.execute(script)

  await db_execute("DELETE FROM orphee_data_exports")
  await run("initdb_down", ".down.sql")
  try:
    await db_execute("INSERT INTO orphee_data_exports (user_id, status) VALUES (%s, 'requested')", (user,))
  finally:
    for _ in range(2):                                  # idempotent
      await run("initdb", ".sql")
  (row,) = await db_execute("SELECT status, error_code, legacy_status FROM orphee_data_exports WHERE user_id = %s", (user,))
  assert (row["status"], row["error_code"], row["legacy_status"]) == ("failed", "EXPORT_LEGACY_REQUEST", "requested")
  assert not await db_execute("SELECT 1 FROM orphee_tasks WHERE task_type = 'data_export' AND user_id = %s", (user,))
