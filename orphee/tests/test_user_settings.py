"""User settings: the default watermark (initialised with the account's @) and the theme. The API runs on a
real PostgreSQL database (migration 81 required, otherwise the database tests are skipped); validation is pure."""
import pytest
from pydantic import ValidationError

from app import user_settings
from app.auth import require_auth
from app.main import app

from conftest import db_execute

# ── Pure (no database) ───────────────────────────────────────────────────────

def test_default_watermark_is_the_account_handle():
  assert user_settings.default_watermark("alice") == {"text": "@alice", "color": "0xFFFFFF", "opacity_pct": 70.0}
  assert user_settings.default_watermark("@alice")["text"] == "@alice"          # no double @


def test_view_without_a_row_returns_defaults():
  view = user_settings.settings_view({"username": "alice"}, None)
  assert view["watermark"]["customized"] is False and view["watermark"]["text"] == "@alice"
  assert view["theme"] == "dark" and view["updated_at"] is None


def test_view_merges_a_partial_stored_watermark_with_defaults():
  view = user_settings.settings_view({"username": "alice"}, {"watermark": {"text": "@moi"}, "theme": "light", "updated_at": None})
  assert view["watermark"] == {"text": "@moi", "color": "0xFFFFFF", "opacity_pct": 70.0, "customized": True}
  assert view["theme"] == "light"


@pytest.mark.parametrize("bad", [
  {"text": "   "}, {"text": "x" * 101}, {"color": "rouge"}, {"color": "#FF0000"}, {"opacity_pct": 101}, {"opacity_pct": -1}, {"inconnu": 1},
])
def test_watermark_patch_rejects_invalid_values(bad):
  with pytest.raises(ValidationError):
    user_settings.WatermarkPatch(**bad)


# ── API ─────────────────────────────────────────────────────────────────────

@pytest.fixture
async def api(api):
  """The shared signed-in client, skipped until migration 81 is applied."""
  if not (await db_execute("SELECT to_regclass('orphee_user_settings') AS t"))[0]["t"]:
    pytest.skip("Migration 81 missing (orphee_user_settings): apply athena/initdb/81_ to the test database.")
  return api


async def test_defaults_before_any_save(api, db_user):
  body = api.get("/me/settings").json()
  assert body["watermark"] == {"text": f"@{db_user['username']}", "color": "0xFFFFFF", "opacity_pct": 70.0, "customized": False}
  assert body["theme"] == "dark"
  assert (await db_execute("SELECT count(*) AS n FROM orphee_user_settings WHERE user_id = %s", (db_user["id"],)))[0]["n"] == 0   # nothing written


async def test_patching_the_watermark_is_partial_and_persists(api, db_user):
  first = api.patch("/me/settings", json={"watermark": {"text": "@ma_chaine", "opacity_pct": 40}}).json()
  assert first["watermark"] == {"text": "@ma_chaine", "color": "0xFFFFFF", "opacity_pct": 40.0, "customized": True}
  second = api.patch("/me/settings", json={"watermark": {"color": "0x00FF00"}}).json()
  assert second["watermark"]["text"] == "@ma_chaine" and second["watermark"]["color"] == "0x00FF00"   # the rest is kept
  assert api.get("/me/settings").json()["watermark"]["opacity_pct"] == 40.0


async def test_theme_is_saved_independently_of_the_watermark(api):
  assert api.patch("/me/settings", json={"theme": "light"}).json()["theme"] == "light"
  body = api.get("/me/settings").json()
  assert body["theme"] == "light" and body["watermark"]["customized"] is False


async def test_null_watermark_goes_back_to_the_account_handle(api, db_user):
  api.patch("/me/settings", json={"watermark": {"text": "@autre"}})
  body = api.patch("/me/settings", json={"watermark": None}).json()
  assert body["watermark"]["text"] == f"@{db_user['username']}" and body["watermark"]["customized"] is False


async def test_every_change_archives_the_previous_state_and_identical_saves_write_nothing(api, db_user):
  api.patch("/me/settings", json={"theme": "light"})
  api.patch("/me/settings", json={"theme": "light"})                    # identique : pas d'archive
  api.patch("/me/settings", json={"watermark": {"text": "@v1"}})
  api.patch("/me/settings", json={"watermark": {"text": "@v2"}})
  history = await db_execute("SELECT watermark, theme FROM orphee_user_settings_history WHERE user_id = %s ORDER BY replaced_at", (db_user["id"],))
  assert len(history) == 2
  assert history[0]["watermark"] is None and history[0]["theme"] == "light"
  assert history[1]["watermark"]["text"] == "@v1"


async def test_invalid_values_are_refused(api):
  assert api.patch("/me/settings", json={"theme": "rose"}).status_code == 422
  assert api.patch("/me/settings", json={"watermark": {"text": ""}}).status_code == 422
  assert api.patch("/me/settings", json={"watermark": {"opacity_pct": 500}}).status_code == 422
  assert api.patch("/me/settings", json={"police": "x"}).status_code == 422


async def test_settings_belong_to_the_caller(api, db_user):
  import uuid
  other = (await db_execute(
    "INSERT INTO orphee_users (id, username, password_hash) VALUES (%s, %s, 'x') RETURNING *",
    (str(uuid.uuid4()), f"other-{uuid.uuid4().hex[:8]}")))[0]
  try:
    api.patch("/me/settings", json={"theme": "light"})
    app.dependency_overrides[require_auth] = lambda: other
    assert api.get("/me/settings").json()["theme"] == "dark"            # another account's settings do not leak
  finally:
    await db_execute("DELETE FROM orphee_users WHERE id = %s", (other["id"],))
