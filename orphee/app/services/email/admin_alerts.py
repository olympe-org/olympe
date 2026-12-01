"""Alerts sent to the administrators: proxy, budget, AI billing and disk space."""
import html
from ...config import RESEND_API_KEY
from .common import _clipper_wrap, _get_admin_emails, deliver


async def send_pi_circuit_breaker_alert(resource_name: str, open_seconds: float) -> None:
  """One admin alert when the circuit breaker opens. The caller deduplicates it
  (task_queue.circuit_breaker_should_alert)."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  body = (
    f"<p>Le disjoncteur « {html.escape(resource_name)} » vient de s'ouvrir après des échecs "
    f"consécutifs (403/429/connexion refusée/timeout SOCKS) : les tâches concernées sont "
    f"remises en file sans consommer de tentative pendant {int(open_seconds)}s, puis une seule "
    f"tâche sonde sera retentée avant fermeture.</p>"
  )

  await deliver(admin_emails, f"🚨 Disjoncteur ouvert — {resource_name}", _clipper_wrap("Disjoncteur ouvert", body))


async def send_budget_cap_alert(resource_name: str) -> None:
  """Admin alert when an AI budget cap is reached, deduplicated by the caller. Running tasks continue;
  only new ones are refused."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  period = "journalier" if "daily" in resource_name else "mensuel"
  body = (
    f"<p>Le plafond budgétaire {period} de l'IA (Gemini/Whisper/verify) est atteint : "
    f"les nouvelles analyses sont refusées jusqu'à la réinitialisation naturelle de la période. "
    f"Les analyses déjà lancées se terminent normalement.</p>"
  )

  await deliver(admin_emails, f"🚨 Plafond budgétaire {period} atteint", _clipper_wrap("Plafond budgétaire atteint", body))


async def send_budget_warning_alert(resource_name: str, spent: float, cap: float) -> None:
  """The AI spending is close to a cap. Sent once per day or per month (the caller sees to it)."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  daily = "daily" in resource_name
  period, of_period = ("journalier", "du jour") if daily else ("mensuel", "du mois")
  percent = int(spent / cap * 100)
  body = (
    f"<p>La dépense IA estimée {of_period} atteint {spent:.2f} $ sur un plafond de {cap:.2f} $ "
    f"({percent} %).</p><p>Rien n'est bloqué pour l'instant. Au plafond, les nouvelles analyses seront "
    f"refusées.</p>"
  )

  await deliver(admin_emails, f"⚠️ Plafond budgétaire {period} : {percent} % atteints", _clipper_wrap("Plafond budgétaire bientôt atteint", body))


# provider name carried by the error -> (company, what was being done, where to look)
def _ai_provider(provider: str | None) -> tuple[str, str, str]:
  name = (provider or "").lower()
  if name.startswith("openai"):
    return "OpenAI", "la transcription (Whisper)", "la facturation et les limites du compte OpenAI"
  if name.startswith("gemini"):
    usage = ("la vérification des moments" if "verify" in name
             else "la traduction" if "traduction" in name else "la détection des moments")
    return "Gemini", usage, "la facturation de Google AI Studio"
  return "du service IA", "un appel IA", "la facturation du fournisseur"


async def send_ai_billing_alert(provider: str | None) -> None:
  """The billing breaker has just opened. Sent once per opening (see budget.handle_billing_exhausted)."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  company, usage, where = _ai_provider(provider)
  of_company = company if company.startswith("du ") else f"de {company}"
  subject = f"🚨 Crédits ou limite de dépense {company} épuisés — clipper IA suspendu"
  body = (
    f"<p>Le fournisseur {of_company} a refusé un appel pendant {usage} : crédits épuisés ou limite de "
    f"dépense atteinte.</p><p>Les nouvelles analyses sont refusées pour tous les comptes. À vérifier : "
    f"{where}. Ensuite, réarme le disjoncteur dans l'admin.</p>"
  )

  await deliver(admin_emails, subject, _clipper_wrap("Service IA suspendu", body))


async def send_storage_alert(percent_used: float, free_bytes: int) -> None:
  """Admin alert: the disk is too full and new tasks wait. Deduplicated by storage/reservations.py."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return
  body = (
    f"<p>Le disque de stockage est rempli à {percent_used:.0f} % ({free_bytes / 1024 ** 3:.1f} Go libres) : "
    "les <strong>nouvelles tâches attendent</strong> (remises en file sans consommer de tentative) ; "
    "celles déjà en cours vont au bout. Le nettoyeur purge en priorité ce qui est expirable.</p>"
    "<p>Si ça persiste : purge manuelle (proxys, rendus expirés…) depuis les outils admin de stockage.</p>"
  )
  await deliver(admin_emails, f"🚨 Disque plein à {percent_used:.0f} % — nouvelles tâches en attente", _clipper_wrap("Disque de stockage presque plein", body))
