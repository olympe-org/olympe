"""Réservation d'espace disque : une tâche estime l'espace dont elle a besoin
AVANT de démarrer et le réserve ; si le disque ne peut pas l'absorber, elle
est remise en file SANS consommer de tentative et réessaie plus tard.

    disponible = espace libre du disque − réservations en cours − marge de sécurité

Le calcul et l'insertion se font sous un verrou consultatif transactionnel :
deux tâches simultanées ne peuvent jamais réserver la même place. Les
réservations sont libérées à la fin de la tâche (gestionnaire de contexte), à
sa remise en file, et par le reaper pour les tâches mortes.

Seuils (% du disque utilisé, réglables) : au-delà du seuil de BLOCAGE (85 %)
aucune nouvelle tâche ne démarre (les tâches en cours vont au bout) et l'admin
reçoit UNE alerte (dédupliquée) ; le seuil de PURGE (75 %) déclenche la purge
anticipée du nettoyeur (cleaner.py). Voir orphee/docs/storage.md."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Optional

import psycopg
from psycopg.rows import dict_row

from .. import task_queue
from ..config import DATABASE_URL, STORAGE_ALERT_DEDUP_SECONDS, STORAGE_RESERVATION_RETRY_SECONDS
from ..pg import fetch_one
from . import fsops
from .settings import MB, Policy, load_policy

# Même rôle que CLEANER_LOCK_KEY : sérialise calcul + insertion.
RESERVATION_LOCK_KEY = 7_346_202
ALERT_BLOCKED = "storage_blocked"

KIND_ANALYSIS = "analysis"
KIND_RESTORE = "source_restore"
KIND_RENDER = "montage_render"
KIND_TRANSCRIBE = "extract_transcribe"
KIND_DOWNLOAD = "video_download"

# Une tâche réserve au moins ceci (fichiers temporaires, miniatures, journaux).
MIN_RESERVATION_BYTES = 20 * MB
# Durée supposée d'un téléchargement simple dont la durée est inconnue.
DEFAULT_DOWNLOAD_MINUTES = 10.0


# ── Estimation (coefficients mesurés, voir docs/storage.md §4) ──────────────

def _bytes(mb_per_minute: float, minutes: float, factor: float) -> int:
  return int(mb_per_minute * max(minutes, 0.0) * factor * MB)


def estimate_analysis(policy: Policy, minutes: float, native_variants: bool = True) -> int:
  """Proxy 720p + 360p + audio ; hors YouTube (pas de variantes natives), un
  téléchargement 1080p transitoire s'y ajoute."""
  per_minute = policy.mb_per_min_proxy_720p + policy.mb_per_min_lowres_360p + policy.mb_per_min_audio
  if not native_variants:
    per_minute += policy.mb_per_min_source_1080p
  return max(_bytes(per_minute, minutes, policy.working_factor), MIN_RESERVATION_BYTES)


def estimate_restore(policy: Policy, minutes: float, native_variants: bool = True) -> int:
  per_minute = policy.mb_per_min_proxy_720p + policy.mb_per_min_audio
  if not native_variants:
    per_minute += policy.mb_per_min_source_1080p
  return max(_bytes(per_minute, minutes, policy.working_factor), MIN_RESERVATION_BYTES)


def estimate_render(policy: Policy, output_minutes: float, source_minutes: float) -> int:
  """Vidéo finale + segments 1080p téléchargés + clips préparés."""
  per_minute_output = policy.mb_per_min_render
  total = _bytes(per_minute_output, output_minutes, policy.working_factor)
  total += _bytes(policy.mb_per_min_source_1080p, source_minutes, policy.working_factor)
  return max(total, MIN_RESERVATION_BYTES)


def estimate_transcribe(policy: Policy, minutes: float) -> int:
  return max(_bytes(policy.mb_per_min_audio, minutes, policy.working_factor), MIN_RESERVATION_BYTES)


def estimate_download(policy: Policy, minutes: Optional[float]) -> int:
  return max(_bytes(policy.mb_per_min_source_1080p, minutes or DEFAULT_DOWNLOAD_MINUTES, policy.working_factor), MIN_RESERVATION_BYTES)


# ── État du disque ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DiskState:
  total: int
  free: int
  used_percent: float
  reserved: int
  available: int          # free − reserved − marge (peut être négatif)
  blocked: bool           # seuil de blocage atteint


def compute_state(usage: fsops.DiskUsage, reserved: int, policy: Policy) -> DiskState:
  return DiskState(
    total=usage.total, free=usage.free, used_percent=usage.used_percent, reserved=reserved,
    available=usage.free - reserved - policy.safety_margin_bytes,
    blocked=usage.used_percent >= policy.block_threshold_percent,
  )


async def reserved_bytes() -> int:
  row = await fetch_one("SELECT coalesce(sum(bytes), 0)::bigint AS total FROM orphee_storage_reservations WHERE released_at IS NULL")
  return int(row["total"])


async def current_state(policy: Optional[Policy] = None) -> DiskState:
  policy = policy or await load_policy()
  return compute_state(fsops.disk_usage(), await reserved_bytes(), policy)


# ── Réservation ──────────────────────────────────────────────────────────────

async def try_reserve(task_id: str, kind: str, needed: int, policy: Optional[Policy] = None) -> bool:
  """Réserve `needed` octets pour la tâche. Idempotent (une tâche déjà
  titulaire d'une réservation reste servie : une reprise ne se réserve pas
  deux fois). False si le disque est au seuil de blocage ou manque de place."""
  policy = policy or await load_policy()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT pg_advisory_xact_lock(%s)", (RESERVATION_LOCK_KEY,))
      await cur.execute("SELECT 1 FROM orphee_storage_reservations WHERE task_id = %s AND released_at IS NULL", (task_id,))
      if await cur.fetchone():
        await conn.commit()
        return True
      await cur.execute("SELECT coalesce(sum(bytes), 0)::bigint AS total FROM orphee_storage_reservations WHERE released_at IS NULL")
      state = compute_state(fsops.disk_usage(), int((await cur.fetchone())["total"]), policy)
      if state.blocked or needed > state.available:
        await conn.commit()
        return False
      await cur.execute(
        "INSERT INTO orphee_storage_reservations (task_id, kind, bytes) VALUES (%s, %s, %s)", (task_id, kind, needed),
      )
    await conn.commit()
  return True


async def release(task_id: str) -> None:
  await fetch_one(
    "UPDATE orphee_storage_reservations SET released_at = now() WHERE task_id = %s AND released_at IS NULL RETURNING id", (task_id,),
  )


async def release_orphaned() -> int:
  """Libère les réservations dont la tâche n'est plus prise par un worker
  (terminée, échouée, annulée, supprimée, ou remise en file par le reaper
  après la mort de son worker). Appelé par la boucle du reaper."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_storage_reservations r SET released_at = now()
        WHERE r.released_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM orphee_tasks t WHERE t.id = r.task_id AND t.status IN ('leased', 'running'))
        RETURNING r.id
        """,
      )
      released = await cur.fetchall()
    await conn.commit()
  if released:
    print(f"[storage] {len(released)} réservation(s) d'espace libérée(s) (tâche terminée ou morte)")
  return len(released)


async def should_alert(alert_key: str, dedup_seconds: float = STORAGE_ALERT_DEDUP_SECONDS) -> bool:
  """True pour UN seul appelant par fenêtre de déduplication."""
  row = await fetch_one(
    """
    INSERT INTO orphee_storage_alert_state (alert_key, last_alerted_at) VALUES (%(key)s, now())
    ON CONFLICT (alert_key) DO UPDATE SET last_alerted_at = now()
      WHERE orphee_storage_alert_state.last_alerted_at < now() - make_interval(secs => %(secs)s)
    RETURNING alert_key
    """,
    {"key": alert_key, "secs": dedup_seconds},
  )
  return row is not None


async def _alert_blocked(state: DiskState) -> None:
  if await should_alert(ALERT_BLOCKED):
    from ..services import email  # import tardif : email importe beaucoup
    try:
      await email.send_storage_alert(state.used_percent, state.free)
    except Exception as e:
      print(f"[storage] alerte disque non envoyée : {e}")


@asynccontextmanager
async def reservation(lease: Optional[task_queue.TaskLease], kind: str, needed: int):
  """Réserve pour la durée de la tâche ; sinon remise en file SANS consommer
  de tentative. Sans bail (usage direct, tests) : aucune réservation."""
  if lease is None:
    yield
    return
  policy = await load_policy()
  if not await try_reserve(lease.task_id, kind, needed, policy):
    state = await current_state(policy)
    if state.blocked:
      await _alert_blocked(state)
    raise task_queue.TaskRequeueWithoutAttempt(
      f"Espace disque insuffisant ({state.used_percent:.0f} % utilisé, {max(state.available, 0) // MB} Mo disponibles, "
      f"{needed // MB} Mo nécessaires) : la tâche attend.",
      retry_delay_seconds=STORAGE_RESERVATION_RETRY_SECONDS,
    )
  try:
    yield
  finally:
    try:
      await release(lease.task_id)
    except Exception as e:  # le reaper libérera
      print(f"[storage] libération de la réservation task={lease.task_id} échouée ({e}) — le reaper s'en chargera")
