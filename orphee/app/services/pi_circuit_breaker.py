"""Disjoncteur Pi/proxy résidentiel partagé (brief phase B, tâche 2,
2026-11-18) — extrait de clipper_pipeline.py (suite, 2026-11-18) pour être
réutilisé aussi par le téléchargement simple sur la file (tâche 6) : même
ressource physique (le même Raspberry Pi/proxy résidentiel), donc le MÊME
disjoncteur doit voir les échecs des deux, pas deux disjoncteurs séparés
qui se contrediraient sur l'état réel du Pi."""
import re

from .. import task_queue
from ..config import PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS, PI_CIRCUIT_BREAKER_OPEN_SECONDS
from .email import send_pi_circuit_breaker_alert

# Échecs considérés comme un problème du proxy/Pi lui-même (brief : "403/429/
# connexion refusée/timeout SOCKS") — distinct de toute autre erreur de
# téléchargement (vidéo corrompue, plage non supportée...) qui ne doit
# JAMAIS alimenter le disjoncteur.
PI_CONNECTIVITY_ERROR_PATTERN = re.compile(
  r"\b(403|429)\b|connection refused|socks\w*|timed? ?out", re.IGNORECASE,
)


async def record_pi_download_outcome(apply_proxy: bool, ok: bool, error_message: str | None = None) -> None:
  """Alimente le disjoncteur partagé — no-op si ce téléchargement précis ne
  passait pas par le proxy résidentiel. Un seul mail admin par OUVERTURE
  (déduplication déjà assurée par task_queue.circuit_breaker_should_alert)."""
  if not apply_proxy:
    return
  if ok:
    await task_queue.circuit_breaker_record_success(task_queue.RESOURCE_PI_DOWNLOAD)
    return
  if not PI_CONNECTIVITY_ERROR_PATTERN.search(error_message or ""):
    return
  result = await task_queue.circuit_breaker_record_failure(task_queue.RESOURCE_PI_DOWNLOAD)
  if result["just_opened"] and await task_queue.circuit_breaker_should_alert(
    task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS,
  ):
    await send_pi_circuit_breaker_alert(task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_OPEN_SECONDS)
