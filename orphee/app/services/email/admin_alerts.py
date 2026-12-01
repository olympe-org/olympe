"""Alerts sent to the administrators: proxy, budget, AI billing and disk space."""
import math

from ... import deeplinks
from ...config import RESEND_API_KEY
from . import design, formats
from .common import _get_admin_emails, deliver


def _alert(**content) -> design.Mail:
  return design.render(reason=design.ADMIN, **content)


async def _send_to_admins(build, *args) -> None:
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return
  await deliver(admin_emails, *build(*args))


def proxy_down_mail(resource_name: str, open_seconds: float) -> design.Mail:
  minutes = max(1, math.ceil(open_seconds / 60))
  pause = f"{minutes} {formats.plural(minutes, 'minute', 'minutes')}"
  return _alert(
    subject="🚨 Téléchargements en pause : le proxy ne répond plus",
    preheader=f"Les téléchargements reprennent seuls dans {pause}.", color=design.RED,
    status="Téléchargements en pause", title="Le proxy de téléchargement ne {mark}", highlight="répond plus",
    blocks=[
      design.paragraph(design.phrase(
        "Il a échoué plusieurs fois de suite. Les téléchargements touchés sont remis en file {pause}, sans perdre "
        "d'essai. Ensuite, un seul est retenté pour vérifier si le proxy est revenu.",
        pause=design.strong(f"pendant {pause}"))),
      design.note("Rien à faire si ça repart. Si ce mail revient, vérifie le proxy.", gap=14),
      design.technical(f"Disjoncteur : {resource_name} · erreurs : 403 / 429 / connexion refusée / délai SOCKS · "
                       f"pause : {int(open_seconds)} s"),
      design.button("Ouvrir l'état du service", deeplinks.admin_url("status")),
    ],
  )


def _is_daily(resource_name: str) -> bool:
  return "daily" in resource_name


def _spending(resource_name: str, spent: float, cap: float, color: str) -> design.Markup:
  label = "Dépense estimée aujourd'hui" if _is_daily(resource_name) else "Dépense estimée ce mois"
  return design.gauge(label, f"{formats.number(spent, 2)} $ sur {formats.whole_or(cap, 2)} $", spent / cap * 100, color)


def budget_warning_mail(resource_name: str, spent: float, cap: float) -> design.Mail:
  daily = _is_daily(resource_name)
  period = "du jour" if daily else "du mois"
  percent = f"{int(spent / cap * 100)} %"
  until = "jusqu'à demain" if daily else "jusqu'au mois prochain"
  return _alert(
    subject=f"⚠️ Budget IA {period} : {percent} atteints",
    preheader="Rien n'est bloqué pour l'instant.", color=design.AMBER, status="À surveiller",
    title=f"Le budget IA {period} est à {{mark}}", highlight=percent,
    blocks=[
      _spending(resource_name, spent, cap, design.AMBER),
      design.paragraph(f"Rien n'est bloqué pour l'instant. Au plafond, les nouvelles analyses seront refusées {until}."),
      design.button("Ouvrir Coûts et IA", deeplinks.admin_url("costs")),
    ],
  )


def budget_cap_mail(resource_name: str, spent: float, cap: float) -> design.Mail:
  daily = _is_daily(resource_name)
  period = "du jour" if daily else "du mois"
  reset = "jusqu'à demain" if daily else "jusqu'au mois prochain"
  return _alert(
    subject=f"🚨 Budget IA {period} atteint : analyses refusées",
    preheader="Les analyses déjà lancées se terminent normalement.", color=design.RED, status="Analyses refusées",
    title=f"Le budget IA {period} est {{mark}}", highlight="atteint",
    blocks=[
      _spending(resource_name, spent, cap, design.RED),
      design.paragraph(f"Les nouvelles analyses sont refusées pour tous les comptes {reset}, quand le compteur repart "
                       "à zéro. Celles déjà lancées se terminent normalement."),
      design.note("Pour reprendre avant : monte le plafond dans les réglages.", gap=14),
      design.button("Ouvrir Coûts et IA", deeplinks.admin_url("costs")),
    ],
  )


# provider name carried by the error -> (company, what was being done, where to look)
def _ai_provider(provider: str | None) -> tuple[str, str, str]:
  name = (provider or "").lower()
  if name.startswith("openai"):
    return "OpenAI", "la transcription", "la page de facturation du compte OpenAI"
  if name.startswith("gemini"):
    usage = ("la vérification des moments" if "verify" in name
             else "la traduction" if "traduction" in name else "la détection des moments")
    return "Gemini", usage, "la console Google AI Studio"
  return "Le service IA", "un traitement", "le compte du fournisseur"


def ai_billing_mail(provider: str | None) -> design.Mail:
  company, usage, where = _ai_provider(provider)
  return _alert(
    subject=f"🚨 {company} refuse les appels : Clips IA suspendu",
    preheader="Crédits épuisés ou limite de dépense atteinte.", color=design.RED, status="Clips IA suspendu",
    title=f"{company} {{mark}} les appels", highlight="refuse",
    blocks=[
      design.paragraph(design.phrase(
        "{company} a refusé un appel pendant {usage} : crédits épuisés, ou limite de dépense atteinte. {effect}",
        company=company, usage=usage,
        effect=design.strong("Les nouvelles analyses sont refusées pour tous les comptes."))),
      design.box("Ce qu'il faut faire", f"1. Vérifie les crédits et la limite de dépense sur {where}.",
                 "2. Ensuite seulement, réarme la facturation IA dans l'admin."),
      design.button("Réarmer dans l'admin", deeplinks.admin_url("costs")),
    ],
  )


def storage_mail(percent_used: float, free_bytes: int) -> design.Mail:
  percent = f"{formats.number(percent_used)} %"
  free = free_bytes / 1024 ** 3
  free_text = formats.number(free) if free >= 10 else formats.number(free, 1)
  return _alert(
    subject=f"🚨 Disque plein à {percent} : nouvelles tâches en attente",
    preheader="Les tâches en cours vont au bout.", color=design.RED, status="Nouvelles tâches en attente",
    title="Le disque est presque {mark}", highlight="plein",
    blocks=[
      design.gauge("Disque utilisé", f"{percent} · {free_text} Go libres", percent_used, design.RED),
      design.paragraph(design.phrase(
        "Les {waiting}, sans perdre d'essai. Celles déjà en cours vont au bout. Le nettoyage automatique retire "
        "d'abord ce qui a expiré.", waiting=design.strong("nouvelles tâches attendent"))),
      design.note("Si ça dure : lance un nettoyage manuel (rendus expirés, fichiers temporaires…) dans l'admin.", gap=14),
      design.button("Ouvrir Stockage", deeplinks.admin_url("storage")),
    ],
  )


async def send_pi_circuit_breaker_alert(resource_name: str, open_seconds: float) -> None:
  """One admin alert when the circuit breaker opens. The caller deduplicates it
  (task_queue.circuit_breaker_should_alert)."""
  await _send_to_admins(proxy_down_mail, resource_name, open_seconds)


async def send_budget_cap_alert(resource_name: str, spent: float, cap: float) -> None:
  """Admin alert when an AI budget cap is reached, deduplicated by the caller. Running tasks continue;
  only new ones are refused."""
  await _send_to_admins(budget_cap_mail, resource_name, spent, cap)


async def send_budget_warning_alert(resource_name: str, spent: float, cap: float) -> None:
  """The AI spending is close to a cap. Sent once per day or per month (the caller sees to it)."""
  await _send_to_admins(budget_warning_mail, resource_name, spent, cap)


async def send_ai_billing_alert(provider: str | None) -> None:
  """The billing breaker has just opened. Sent once per opening (see budget.handle_billing_exhausted)."""
  await _send_to_admins(ai_billing_mail, provider)


async def send_storage_alert(percent_used: float, free_bytes: int) -> None:
  """Admin alert: the disk is too full and new tasks wait. Deduplicated by storage/reservations.py."""
  await _send_to_admins(storage_mail, percent_used, free_bytes)
