"""Garde-fou argent (brief phase B, tâche 3, 2026-11-18) : décide si une
NOUVELLE analyse (coût Gemini/Whisper potentiel) peut être lancée — jamais
appliqué à une tâche déjà en cours, qui finit toujours normalement.

Deux raisons de refuser, vérifiées dans cet ordre :
1. disjoncteur de facturation armé (solde prépayé épuisé, 402) ;
2. plafond budgétaire journalier/mensuel global atteint (coûts RÉELS
   enregistrés — Gemini détection + verify + Whisper, tous utilisateurs).
"""
from datetime import datetime, timezone

from .. import admin_settings, clipper_store, task_queue
from ..config import BUDGET_CAP_ALERT_DEDUP_SECONDS, BUDGET_DAILY_CAP_USD, BUDGET_MONTHLY_CAP_USD
from .clipper_errors import ClipperError
from .email import send_budget_cap_alert, send_gemini_quota_alert

_RESOURCE_DAILY_CAP = "budget_daily_cap"
_RESOURCE_MONTHLY_CAP = "budget_monthly_cap"


async def assert_launch_allowed() -> None:
  """Lève un ClipperError si une nouvelle analyse ne doit pas être lancée
  maintenant — à appeler AVANT toute écriture (crédit, enqueue) pour un
  lancement qui peut réellement coûter (brief phase B, tâches 3 et 4)."""
  await assert_ai_spend_allowed()
  # Kill switch MANUEL (tâche 4) — distinct du disjoncteur de facturation
  # (automatique, sur 402) : un admin peut suspendre les analyses pour
  # n'importe quelle autre raison, et le réarme lui-même de la même façon.
  if await admin_settings.get_effective("kill_switch_analyses", False):
    raise ClipperError(
      "PROVIDER_BILLING_EXHAUSTED",
      "Les analyses sont temporairement suspendues par l'équipe.",
      action="Réessaie plus tard.",
    )


async def assert_ai_spend_allowed() -> None:
  """Toute NOUVELLE dépense IA (analyse, traduction de sous-titres) : refusée
  si le disjoncteur de facturation est armé ou si un plafond est atteint."""
  if await clipper_store.db_is_billing_kill_switch_active():
    raise ClipperError(
      "PROVIDER_BILLING_EXHAUSTED",
      "Le service IA est temporairement suspendu (solde épuisé), en attente de réarmement par l'équipe.",
      action="Réessaie plus tard.",
    )
  cap_error = await check_budget_caps()
  if cap_error is not None:
    raise cap_error


async def check_budget_caps() -> ClipperError | None:
  """None si aucun plafond n'est dépassé (ou désactivé, à 0) — sinon la
  ClipperError à lever, après avoir déjà déclenché l'alerte admin
  dédupliquée. Plafonds réglables en admin (tâche 4), repli sur
  BUDGET_*_CAP_USD (config env, tâche 3) si jamais réglés."""
  now = datetime.now(timezone.utc)
  daily_cap = await admin_settings.get_effective("budget_daily_cap_usd", BUDGET_DAILY_CAP_USD)
  monthly_cap = await admin_settings.get_effective("budget_monthly_cap_usd", BUDGET_MONTHLY_CAP_USD)

  if daily_cap > 0:
    since_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    spent_today = await clipper_store.db_get_global_cost_since(since_today)
    if spent_today >= daily_cap:
      await _alert_once(_RESOURCE_DAILY_CAP)
      return ClipperError(
        "BUDGET_CAP_REACHED", "Le plafond budgétaire journalier de l'IA est atteint pour aujourd'hui.",
        action="Réessaie demain.",
      )

  if monthly_cap > 0:
    since_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    spent_month = await clipper_store.db_get_global_cost_since(since_month)
    if spent_month >= monthly_cap:
      await _alert_once(_RESOURCE_MONTHLY_CAP)
      return ClipperError(
        "BUDGET_CAP_REACHED", "Le plafond budgétaire mensuel de l'IA est atteint pour ce mois.",
        action="Réessaie le mois prochain.",
      )

  return None


async def handle_billing_exhausted(provider_message: str) -> None:
  """Solde prépayé épuisé (402, Gemini OU Whisper/OpenAI — brief phase B,
  tâche 3, 2026-11-18) : arme le disjoncteur de facturation (bloque toute
  NOUVELLE analyse, voir assert_launch_allowed ci-dessus) ET envoie UNE
  alerte admin tant que le disjoncteur reste armé — jamais réarmé
  automatiquement par un appel qui réussirait ailleurs, seul un admin le
  referme (POST /admin/billing-status/rearm). Partagé entre
  clipper_pipeline.py (gemini/whisper pleine vidéo) et
  clipper_extract_transcribe.py (whisper par extrait, tâche 5) — même
  disjoncteur, peu importe quel appel l'a déclenché."""
  await clipper_store.db_activate_billing_kill_switch(provider_message)
  if await clipper_store.gemini_alert_already_sent():
    return
  await clipper_store.set_gemini_alert_sent(True)
  await send_gemini_quota_alert()


async def _alert_once(resource_name: str) -> None:
  # Réutilise le mécanisme de déduplication du disjoncteur Pi (brief tâche
  # 2) — générique (nom de ressource + fenêtre de temps), pas spécifique au
  # disjoncteur lui-même : un plafond budgétaire n'est pas un disjoncteur,
  # mais a EXACTEMENT le même besoin de dédup ("un mail par dépassement,
  # pas un par tentative de lancement refusée").
  if await task_queue.circuit_breaker_should_alert(resource_name, BUDGET_CAP_ALERT_DEDUP_SECONDS):
    await send_budget_cap_alert(resource_name)
