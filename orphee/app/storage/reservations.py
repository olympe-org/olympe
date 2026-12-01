"""Disk space reservation: a task estimates the space it needs BEFORE starting and reserves it; if the
disk cannot take it, the task is requeued without consuming an attempt.

available = free disk space - current reservations - safety margin

Computation and insert run under a transaction advisory lock, so two tasks never reserve the same
space. Reservations are released when the task ends or is requeued, and by the reaper for dead tasks.

Thresholds (% used): at the BLOCK threshold (85 %) no new task starts and admins get one alert; the
PURGE threshold (75 %) triggers an early purge by the cleaner. See docs/storage.md."""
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

# like CLEANER_LOCK_KEY: serialises computation and insert
RESERVATION_LOCK_KEY = 7_346_202
ALERT_BLOCKED = "storage_blocked"

KIND_ANALYSIS = "analysis"
KIND_RESTORE = "source_restore"
KIND_RENDER = "montage_render"
KIND_TRANSCRIBE = "extract_transcribe"
KIND_DOWNLOAD = "video_download"
KIND_EXPORT = "data_export"

# minimum a task reserves (temporary files, thumbnails, logs)
MIN_RESERVATION_BYTES = 20 * MB
# assumed duration of a download whose duration is unknown
DEFAULT_DOWNLOAD_MINUTES = 10.0


# ── Estimates (measured coefficients, docs/storage.md) ──────────────────────

def _bytes(mb_per_minute: float, minutes: float, factor: float) -> int:
  return int(mb_per_minute * max(minutes, 0.0) * factor * MB)


def estimate_analysis(policy: Policy, minutes: float, native_variants: bool = True) -> int:
  """720p proxy, 360p copy and audio; outside YouTube (no native variants) a temporary 1080p download
  is added."""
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
  """Final video, downloaded 1080p segments and prepared clips."""
  per_minute_output = policy.mb_per_min_render
  total = _bytes(per_minute_output, output_minutes, policy.working_factor)
  total += _bytes(policy.mb_per_min_source_1080p, source_minutes, policy.working_factor)
  return max(total, MIN_RESERVATION_BYTES)


def estimate_transcribe(policy: Policy, minutes: float) -> int:
  return max(_bytes(policy.mb_per_min_audio, minutes, policy.working_factor), MIN_RESERVATION_BYTES)


def estimate_download(policy: Policy, minutes: Optional[float]) -> int:
  return max(_bytes(policy.mb_per_min_source_1080p, minutes or DEFAULT_DOWNLOAD_MINUTES, policy.working_factor), MIN_RESERVATION_BYTES)


# ── Disk state ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DiskState:
  total: int
  free: int
  used_percent: float
  reserved: int
  available: int          # free - reserved - margin (may be negative)
  blocked: bool           # block threshold reached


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


# ── Reservation ─────────────────────────────────────────────────────────────

async def try_reserve(task_id: str, kind: str, needed: int, policy: Optional[Policy] = None) -> bool:
  """Reserves `needed` bytes for the task. Idempotent, so a resume never reserves twice. False if the
  disk is at the block threshold or lacks space."""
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
  """Releases reservations of tasks no longer held by a worker. Called by the reaper loop."""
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
  """True for ONE caller per deduplication window."""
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
    from ..services import email  # late import: email pulls in a lot
    try:
      await email.send_storage_alert(state.used_percent, state.free)
    except Exception as e:
      print(f"[storage] alerte disque non envoyée : {e}")


@asynccontextmanager
async def reservation(lease: Optional[task_queue.TaskLease], kind: str, needed: int):
  """Reserves for the duration of the task, or requeues it without consuming an attempt. Without a
  lease (direct use, tests) nothing is reserved."""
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
    except Exception as e:  # the reaper will release it
      print(f"[storage] libération de la réservation task={lease.task_id} échouée ({e}) — le reaper s'en chargera")
