"""Tests d'intégration PostgreSQL RÉELLE pour le disjoncteur de facturation
et le journal global de coûts (brief phase B, tâche 3, 2026-11-18) — même
raison que test_task_queue.py : ces fonctions n'ont de sens qu'avec de
vraies lignes/sommes, pas avec une connexion bouchon."""
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from app import clipper_store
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


@pytest.fixture(autouse=True)
async def reset_billing_state(real_db):
  """orphee_metrics et orphee_global_cost_log sont des états GLOBAUX
  (une seule ligne / tous utilisateurs confondus) — remis à zéro avant et
  après chaque test pour ne jamais polluer le suivant ni un autre fichier
  de tests qui regarderait gemini_alert_sent."""
  async def _reset():
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
      await conn.execute(
        "UPDATE orphee_metrics SET billing_kill_switch_active = FALSE, billing_kill_switch_reason = NULL, "
        "billing_kill_switch_opened_at = NULL, billing_kill_switch_rearmed_by = NULL, billing_kill_switch_rearmed_at = NULL",
      )
      await conn.execute("DELETE FROM orphee_global_cost_log")
      await conn.commit()
  await _reset()
  yield
  await _reset()


# ── Disjoncteur de facturation ──────────────────────────────────────────────

async def test_kill_switch_starts_inactive():
  assert await clipper_store.db_is_billing_kill_switch_active() is False


async def test_activate_sets_active_and_reason():
  await clipper_store.db_activate_billing_kill_switch("Gemini 402")

  assert await clipper_store.db_is_billing_kill_switch_active() is True
  state = await clipper_store.db_get_billing_kill_switch_state()
  assert state["billing_kill_switch_reason"] == "Gemini 402"
  assert state["billing_kill_switch_opened_at"] is not None


async def test_activate_is_idempotent_keeps_the_first_reason_and_timestamp():
  """Le PREMIER déclenchement fait foi pour l'admin qui diagnostique — un
  2e appel (ex. Whisper qui échoue aussi juste après) ne doit pas écraser
  la raison/l'horodatage d'origine (brief phase B, tâche 3)."""
  await clipper_store.db_activate_billing_kill_switch("Gemini 402")
  state1 = await clipper_store.db_get_billing_kill_switch_state()

  await clipper_store.db_activate_billing_kill_switch("Whisper 402")
  state2 = await clipper_store.db_get_billing_kill_switch_state()

  assert state2["billing_kill_switch_reason"] == "Gemini 402"
  assert state2["billing_kill_switch_opened_at"] == state1["billing_kill_switch_opened_at"]


async def test_rearm_clears_active_and_records_who_and_when():
  await clipper_store.db_activate_billing_kill_switch("Gemini 402")
  admin_id = "00000000-0000-0000-0000-000000000001"

  await clipper_store.db_rearm_billing_kill_switch(admin_id)

  assert await clipper_store.db_is_billing_kill_switch_active() is False
  state = await clipper_store.db_get_billing_kill_switch_state()
  assert state["billing_kill_switch_reason"] is None
  assert state["billing_kill_switch_opened_at"] is None
  assert str(state["billing_kill_switch_rearmed_by"]) == admin_id
  assert state["billing_kill_switch_rearmed_at"] is not None


async def test_rearm_is_not_automatic_a_later_success_never_clears_it():
  """Brief phase B, tâche 3 : seul un admin referme le disjoncteur — rien
  dans ce module ne le referme tout seul. Vérifié négativement : il n'existe
  aucune fonction "clear_on_success" à appeler ici, seule db_rearm_billing_
  kill_switch (qui exige explicitement un admin_user_id) le fait."""
  await clipper_store.db_activate_billing_kill_switch("Gemini 402")
  assert await clipper_store.db_is_billing_kill_switch_active() is True
  # Rien d'autre que db_rearm_billing_kill_switch ne doit exister pour ça.
  assert not hasattr(clipper_store, "clear_billing_kill_switch")
  assert await clipper_store.db_is_billing_kill_switch_active() is True


# ── Journal global de coûts ──────────────────────────────────────────────────

async def test_log_global_cost_ignores_zero_or_negative_amounts():
  await clipper_store.db_log_global_cost("gemini_whisper", 0.0)
  await clipper_store.db_log_global_cost("gemini_whisper", -1.0)

  total = await clipper_store.db_get_global_cost_since(datetime.now(timezone.utc) - timedelta(days=1))
  assert total == 0.0


async def test_log_global_cost_sums_across_sources():
  await clipper_store.db_log_global_cost("gemini_whisper", 1.5)
  await clipper_store.db_log_global_cost("verify", 0.25)

  total = await clipper_store.db_get_global_cost_since(datetime.now(timezone.utc) - timedelta(days=1))
  assert total == pytest.approx(1.75)


async def test_get_global_cost_since_excludes_entries_before_the_window():
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_global_cost_log (occurred_at, source, usd_amount) VALUES (now() - interval '2 days', 'gemini_whisper', 99.0)",
    )
    await conn.commit()
  await clipper_store.db_log_global_cost("gemini_whisper", 1.0)  # dans la fenêtre

  total = await clipper_store.db_get_global_cost_since(datetime.now(timezone.utc) - timedelta(hours=1))
  assert total == pytest.approx(1.0)  # la ligne vieille de 2 jours n'est pas comptée
