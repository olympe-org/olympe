"""Tests d'intégration PostgreSQL RÉELLE pour admin_settings.py (brief phase
B, tâche 4, 2026-11-18) — versionnement, rollback, audit, cache court,
sémantique "prix en vigueur à une date passée" (effective_from)."""
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from app import admin_settings
from app.config import DATABASE_URL

pytestmark = pytest.mark.asyncio


async def _db_available() -> bool:
  try:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, connect_timeout=2):
      return True
  except Exception:
    return False


@pytest.fixture
async def real_db():
  if not await _db_available():
    pytest.skip("Pas de PostgreSQL réel joignable via DATABASE_URL — tests d'intégration.")


@pytest.fixture
async def setting_key(real_db):
  """Clé unique par test — jamais de collision avec un réglage réel, le
  cache (keyed par chaîne) ne peut jamais mélanger deux tests entre eux, et
  les lignes écrites (orphee_admin_settings + son audit) sont supprimées en
  fin de test : aucune donnée laissée en base (brief, suite tâche 4,
  2026-11-18 — "confirme qu'ils ne laissent aucune donnée")."""
  key = f"test-setting-{uuid.uuid4().hex[:10]}"
  yield key
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("DELETE FROM orphee_admin_settings WHERE setting_key = %s", (key,))
    await conn.execute("DELETE FROM orphee_admin_settings_audit WHERE setting_key = %s", (key,))
    await conn.commit()


@pytest.fixture(autouse=True)
def clear_cache():
  admin_settings._cache.clear()
  yield
  admin_settings._cache.clear()


ADMIN_ID = "00000000-0000-0000-0000-0000000000a1"
ADMIN_ID_2 = "00000000-0000-0000-0000-0000000000a2"


# ── Valeur courante / repli env var ─────────────────────────────────────────

async def test_get_effective_returns_fallback_when_never_set(setting_key):
  value = await admin_settings.get_effective(setting_key, "env-default")
  assert value == "env-default"


async def test_get_current_row_is_none_when_never_set(setting_key):
  assert await admin_settings.get_current_row(setting_key) is None


async def test_set_value_creates_version_1(setting_key):
  version = await admin_settings.set_value(setting_key, "first", ADMIN_ID)
  assert version == 1
  row = await admin_settings.get_current_row(setting_key)
  assert row["value"] == "first"
  assert row["version"] == 1


async def test_get_effective_returns_db_value_once_set(setting_key):
  await admin_settings.set_value(setting_key, {"model": "gemini-x"}, ADMIN_ID)

  value = await admin_settings.get_effective(setting_key, {"model": "env-default"})

  assert value == {"model": "gemini-x"}


async def test_set_value_never_overwrites_increments_version(setting_key):
  v1 = await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  v2 = await admin_settings.set_value(setting_key, "b", ADMIN_ID)

  assert (v1, v2) == (1, 2)
  versions = await admin_settings.list_versions(setting_key)
  assert len(versions) == 2  # les deux existent toujours, jamais supprimées
  assert {v["version"] for v in versions} == {1, 2}
  current = await admin_settings.get_current_row(setting_key)
  assert current["value"] == "b"
  assert current["version"] == 2


# ── Rollback ─────────────────────────────────────────────────────────────────

async def test_rollback_adds_a_new_version_copying_the_old_value(setting_key):
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  await admin_settings.set_value(setting_key, "b", ADMIN_ID)

  new_version = await admin_settings.rollback_to_version(setting_key, 1, ADMIN_ID_2)

  assert new_version == 3  # jamais une réactivation de la version 1 en place
  current = await admin_settings.get_current_row(setting_key)
  assert current["value"] == "a"
  assert current["version"] == 3
  versions = await admin_settings.list_versions(setting_key)
  assert len(versions) == 3  # les 3 existent, aucune supprimée


async def test_rollback_to_unknown_version_raises():
  with pytest.raises(ValueError):
    await admin_settings.rollback_to_version(f"test-{uuid.uuid4().hex[:8]}", 99, ADMIN_ID)


# ── Audit (qui/quoi/quand/avant/après) ──────────────────────────────────────

async def test_set_value_writes_an_audit_entry_with_before_and_after(setting_key):
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  await admin_settings.set_value(setting_key, "b", ADMIN_ID_2)

  entries = await admin_settings.get_audit_log(setting_key)

  assert len(entries) == 2
  latest = entries[0]  # ORDER BY changed_at DESC
  assert latest["action"] == "set"
  assert latest["before_value"] == "a"
  assert latest["after_value"] == "b"
  assert str(latest["changed_by"]) == ADMIN_ID_2


async def test_rollback_writes_an_audit_entry_tagged_rollback(setting_key):
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  await admin_settings.set_value(setting_key, "b", ADMIN_ID)
  await admin_settings.rollback_to_version(setting_key, 1, ADMIN_ID_2)

  entries = await admin_settings.get_audit_log(setting_key)

  assert entries[0]["action"] == "rollback"
  assert entries[0]["before_value"] == "b"
  assert entries[0]["after_value"] == "a"


async def test_first_set_has_before_value_none(setting_key):
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)

  entries = await admin_settings.get_audit_log(setting_key)

  assert entries[0]["before_value"] is None


# ── Cache court + invalidation à l'écriture ─────────────────────────────────

async def test_get_current_row_is_cached_for_now_lookups(setting_key, monkeypatch):
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  await admin_settings.get_current_row(setting_key)  # remplit le cache

  calls = []
  real_connect = admin_settings.psycopg.AsyncConnection.connect
  async def spy_connect(*a, **kw):
    calls.append(1)
    return await real_connect(*a, **kw)
  monkeypatch.setattr(admin_settings.psycopg.AsyncConnection, "connect", spy_connect)

  await admin_settings.get_current_row(setting_key)

  assert calls == []  # servi depuis le cache, aucune connexion DB


async def test_set_value_invalidates_the_cache_immediately(setting_key):
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  await admin_settings.get_current_row(setting_key)  # remplit le cache avec "a"

  await admin_settings.set_value(setting_key, "b", ADMIN_ID)

  row = await admin_settings.get_current_row(setting_key)
  assert row["value"] == "b"  # jamais la valeur "a" périmée du cache


async def test_cache_expires_after_ttl(setting_key, monkeypatch):
  monkeypatch.setattr(admin_settings, "SETTINGS_CACHE_TTL_SECONDS", 0.05)
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)
  await admin_settings.get_current_row(setting_key)

  import time
  time.sleep(0.1)

  hit, _ = admin_settings._cache_get(setting_key)
  assert hit is False  # expiré, doit retomber sur une vraie lecture DB


async def test_historical_as_of_lookup_is_never_cached(setting_key):
  """Une lecture avec `as_of` explicite (prix en vigueur à une date passée)
  ne doit jamais polluer/être servie par le cache des lectures "maintenant"
  (brief phase B, tâche 4) — sa fraîcheur n'a aucun rapport avec le TTL."""
  await admin_settings.set_value(setting_key, "a", ADMIN_ID)

  await admin_settings.get_current_row(setting_key, as_of=datetime.now(timezone.utc))

  hit, _ = admin_settings._cache_get(setting_key)
  assert hit is False


# ── Sémantique "valeur en vigueur à une date passée" (prix, tâche 4) ───────

async def test_effective_from_lets_a_historical_price_be_recovered(setting_key):
  """Cas d'usage central pour les prix (brief : "coût calculé au prix en
  vigueur au moment de l'appel") — une analyse facturée hier doit relire le
  prix d'HIER, même si le prix a changé depuis."""
  yesterday = datetime.now(timezone.utc) - timedelta(days=1)
  tomorrow = datetime.now(timezone.utc) + timedelta(days=1)

  await admin_settings.set_value(setting_key, 1.0, ADMIN_ID, effective_from=yesterday - timedelta(days=10))
  await admin_settings.set_value(setting_key, 2.0, ADMIN_ID, effective_from=tomorrow)  # futur, pas encore en vigueur

  value_now = await admin_settings.get_effective(setting_key, None)
  value_yesterday = await admin_settings.get_effective(setting_key, None, as_of=yesterday)

  assert value_now == 1.0   # le prix "futur" (2.0) n'est pas encore en vigueur
  assert value_yesterday == 1.0


async def test_future_scheduled_value_takes_effect_once_its_date_is_reached(setting_key):
  past = datetime.now(timezone.utc) - timedelta(days=1)
  await admin_settings.set_value(setting_key, "old", ADMIN_ID, effective_from=past)
  await admin_settings.set_value(setting_key, "new", ADMIN_ID, effective_from=past + timedelta(hours=1))

  as_of_before = past + timedelta(minutes=30)
  as_of_after = past + timedelta(hours=2)

  assert await admin_settings.get_effective(setting_key, None, as_of=as_of_before) == "old"
  assert await admin_settings.get_effective(setting_key, None, as_of=as_of_after) == "new"
