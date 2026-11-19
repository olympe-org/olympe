"""Nettoyeur périodique (tourne dans le worker) : applique la politique de
rétention, prévient les utilisateurs avant l'expiration de leurs vidéos et
libère de l'espace en avance quand le disque se remplit.

Un seul nettoyeur actif à la fois (verrou consultatif PostgreSQL : plusieurs
workers peuvent le lancer, un seul travaille). Il ne supprime jamais un
fichier utilisé par une tâche en cours (voir retention.py) ; chaque
suppression est journalisée (chemin, taille, raison) par fsops.delete_path."""
import asyncio
import traceback
from dataclasses import dataclass
from typing import Optional

import psycopg

from ..config import DATABASE_URL, STORAGE_CLEANER_INTERVAL_SECONDS
from ..services import email
from . import fsops, reservations, retention
from .settings import Policy, load_policy

# Entier arbitraire mais fixe : même verrou pour tous les workers.
CLEANER_LOCK_KEY = 7_346_201
# Points de pourcentage sous le seuil visés par une purge d'urgence.
PRESSURE_HYSTERESIS_POINTS = 2.0
_KEEPALIVE_KWARGS = {"keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3}


@dataclass
class CleanupReport:
  result: retention.PurgeResult
  notified_renders: int = 0
  pressure: Optional[dict] = None

  def summary(self) -> str:
    return (f"{len(self.result.items)} élément(s) supprimé(s), {self.result.freed_bytes / 1e6:.0f} Mo libérés, "
            f"{self.notified_renders} vidéo(s) annoncée(s), {len(self.result.failures)} échec(s)")


async def notify_expiring_renders(policy: Policy) -> int:
  """Un mail par utilisateur et par passage, listant ses vidéos qui expirent
  bientôt ; chaque vidéo n'est annoncée qu'UNE fois (marquée avant l'envoi)."""
  if policy.render_expiry_notice_days <= 0:
    return 0
  by_user: dict[str, list[dict]] = {}
  for finder, claim in ((retention.find_renders_to_notify, retention.claim_expiry_notice),
                        (retention.find_jobs_to_notify, retention.claim_job_expiry_notice)):  # rendus ET téléchargements : un seul mail
    for row in await finder(policy.render_ttl_days, policy.render_expiry_notice_days):
      if await claim(str(row["id"])):
        by_user.setdefault(str(row["user_id"]), []).append(row)
  for user_id, renders in by_user.items():
    try:
      await email.send_render_expiry_notice(user_id, renders)
    except Exception as e:  # un mail raté ne doit jamais bloquer le nettoyage
      print(f"[storage] mail d'expiration non envoyé à {user_id} : {e}")
  return sum(len(v) for v in by_user.values())


async def relieve_disk_pressure(policy: Policy, usage: Optional[fsops.DiskUsage] = None) -> Optional[dict]:
  """Au seuil de purge (75 % par défaut), libère de l'espace EN AVANCE, sans
  attendre les durées de rétention : d'abord les proxys/audio non consultés
  depuis le plus longtemps, puis les rendus les plus anciens (les plus proches
  de l'expiration). Ne touche JAMAIS un fichier en cours d'utilisation (tâche
  active, téléchargement en cours) ni un rendu de moins de
  `eviction_min_age_hours`. S'arrête dès que l'utilisation repasse 2 points
  sous le seuil (évite de relancer une purge au passage suivant)."""
  usage = usage or fsops.disk_usage()
  if usage.used_percent < policy.purge_threshold_percent:
    return None
  target_used = usage.total * (policy.purge_threshold_percent - PRESSURE_HYSTERESIS_POINTS) / 100
  to_free = max(int(usage.used - target_used), 0)
  freed = retention.PurgeResult(dry_run=False)

  for row in await retention.find_expirable_sources(0):
    if freed.freed_bytes >= to_free:
      break
    freed.merge(await retention.purge_source_files([row], retention.REASON_EMERGENCY))
  if freed.freed_bytes < to_free:
    candidates = [("render", r) for r in await retention.find_expired_renders(0, only_before_age_hours=policy.eviction_min_age_hours)]
    candidates += [("job", r) for r in await retention.find_expired_jobs(0, only_before_age_hours=policy.eviction_min_age_hours)]
    candidates.sort(key=lambda c: c[1]["finished_at"])                    # les plus anciens d'abord, rendus et téléchargements confondus
    for kind, row in candidates:
      if freed.freed_bytes >= to_free:
        break
      purge = retention.purge_render_files if kind == "render" else retention.purge_job_files
      freed.merge(await purge([row], retention.REASON_EMERGENCY, "expired"))
  return {"used_percent": round(usage.used_percent, 1), "needed_bytes": to_free, "freed_bytes": freed.freed_bytes,
          "result": freed}


async def run_cleanup() -> CleanupReport:
  """Un passage complet (sans verrou : voir run_cleanup_locked)."""
  policy = await load_policy()
  result = retention.PurgeResult(dry_run=False)

  rows = await retention.find_expirable_sources(policy.source_files_ttl_hours)
  result.merge(await retention.purge_source_files(rows, retention.REASON_EXPIRED))

  rows = await retention.find_purged_with_files()
  result.merge(await retention.purge_source_files(rows, retention.REASON_EXPIRED))

  rows = await retention.find_expired_renders(policy.render_ttl_days)
  result.merge(await retention.purge_render_files(rows, retention.REASON_EXPIRED, "expired"))

  rows = await retention.find_expired_jobs(policy.render_ttl_days)           # téléchargements simples : même durée
  result.merge(await retention.purge_job_files(rows, retention.REASON_EXPIRED, "expired"))

  candidates = await retention.find_tmp_candidates(policy.failed_intermediate_ttl_hours, policy.orphan_grace_hours)
  result.merge(await retention.purge_tmp(candidates))

  orphans = await retention.find_orphans(policy.orphan_grace_hours)
  result.merge(await retention.purge_orphans(orphans))

  notified = await notify_expiring_renders(policy)
  pressure = await relieve_disk_pressure(policy)
  if pressure is not None:
    result.merge(pressure.pop("result"))
    print(f"[storage] disque à {pressure['used_percent']} % : purge anticipée, "
          f"{pressure['freed_bytes'] / 1e6:.0f} Mo libérés sur {pressure['needed_bytes'] / 1e6:.0f} Mo visés")
  state = await reservations.current_state(policy)
  if state.blocked:  # les nouvelles tâches attendent : l'admin est prévenu (une alerte par fenêtre)
    await reservations._alert_blocked(state)
  return CleanupReport(result, notified, pressure)


async def run_cleanup_locked() -> Optional[CleanupReport]:
  """Un passage si ce worker obtient le verrou, sinon None (un autre
  nettoyeur travaille déjà). Verrou de SESSION sur une connexion dédiée avec
  keepalive : si le worker meurt, la connexion tombe et PostgreSQL le libère."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True, **_KEEPALIVE_KWARGS) as conn:
    cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (CLEANER_LOCK_KEY,))
    if not (await cursor.fetchone())[0]:
      return None
    try:
      return await run_cleanup()
    finally:
      await conn.execute("SELECT pg_advisory_unlock(%s)", (CLEANER_LOCK_KEY,))


async def cleaner_loop(shutdown: asyncio.Event, interval_seconds: float = STORAGE_CLEANER_INTERVAL_SECONDS) -> None:
  while not shutdown.is_set():
    try:
      report = await run_cleanup_locked()
      if report is not None and (report.result.items or report.notified_renders or report.result.failures):
        print(f"[storage] nettoyage : {report.summary()}")
    except Exception as e:
      print(f"[storage] nettoyeur erreur : {e!r}\n{traceback.format_exc()}")
    try:
      await asyncio.wait_for(shutdown.wait(), timeout=interval_seconds)
    except asyncio.TimeoutError:
      pass
