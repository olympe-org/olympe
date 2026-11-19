"""File d'attente multi-utilisateur sur PostgreSQL (phase A, voir
orphee/docs/task_queue_architecture.md) — dequeue via FOR UPDATE SKIP LOCKED,
équité par utilisateur, bail+heartbeat avec fencing pour empêcher une double
exécution si un worker se bloque ou meurt.

Granularité : une tâche = un "job" au sens actuel (une analyse clipper, plus
tard un rendu/téléchargement) — le détail par étape reste dans
clipper_store.py, cette table ne fait qu'ordonnancer (brief phase A, §2).
"""
import asyncio
import random
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import (
  DATABASE_URL, PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD, PI_CIRCUIT_BREAKER_OPEN_SECONDS,
  RETRY_BACKOFF_BASE_SECONDS, RETRY_BACKOFF_JITTER_RATIO, RETRY_BACKOFF_MAX_SECONDS,
)

# Défense en profondeur (brief phase A, résistance, 2026-11-18) : sans
# heartbeat TCP, une connexion dont le pair est mort sans fermeture propre
# (ex. docker kill -9) peut rester "vivante" côté PostgreSQL pendant un
# temps non borné — directement en cause dans le délai de reprise de 441s
# observé. Détecte une connexion morte en ~20s (10s avant le 1er sondage +
# 3*5s) plutôt que de dépendre des réglages TCP par défaut du système.
_KEEPALIVE_KWARGS = {"keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3}

QUEUED    = "queued"
LEASED    = "leased"
RUNNING   = "running"
DONE      = "done"
FAILED    = "failed"
CANCELLED = "cancelled"

TRANSIENT = "transient"
PERMANENT = "permanent"

# Noms de ressources partagées (brief phase B, tâche 2, 2026-11-18) — seul
# RESOURCE_PI_DOWNLOAD est câblé ce round (voir clipper_pipeline.py) ; les
# trois autres ont leurs créneaux créés (ensure_resource_slots, worker.py)
# mais pas encore de point d'acquisition réel dans le pipeline existant
# (brief phase A), dont les étapes ffmpeg/Gemini/Whisper traversent trop de
# fonctions non familières du bail pour un câblage sûr sous contrainte de
# temps — prêts à l'emploi pour les nouveaux types de tâche à venir (Tâches
# 5/6/7 : transcription, téléchargement, rendu — chacun correspond à UNE
# ressource pour toute sa durée, contrairement à clipper_analysis).
RESOURCE_PI_DOWNLOAD  = "pi_download"
RESOURCE_GEMINI        = "gemini"
RESOURCE_FFMPEG_CPU    = "ffmpeg_cpu"
RESOURCE_TRANSCRIPTION = "transcription"
# Tenu pour TOUTE la durée d'une tâche clipper_analysis (pas par appel
# interne) — limite combien d'analyses tournent en même temps, tous workers
# confondus (brief, suite tâche 2, 2026-11-18).
RESOURCE_ANALYSIS      = "analysis"
# Même esprit, pour le téléchargement simple sur la file (brief, tâche 6,
# 2026-11-18) — distinct de RESOURCE_ANALYSIS : une vague de téléchargements
# simples ne doit jamais affamer les créneaux d'analyse clipper, et
# inversement.
RESOURCE_DOWNLOAD      = "download"


class TaskBusinessFailure(Exception):
  """Un handler de tâche lève ceci pour signaler un échec MÉTIER (pas un bug
  d'infrastructure) — le worker (voir worker.py:_execute_task) le traduit en
  task_queue.fail_task(error_kind=...) plutôt que de masquer l'échec
  derrière un statut 'done' (brief phase A, résistance, 2026-11-18 : "une
  analyse en échec métier doit apparaître en échec aussi au niveau de la
  tâche, sinon la supervision ment"). Générique à tout type de tâche, pas
  spécifique au clipper — voir clipper_task_handler.py pour son usage."""
  def __init__(self, message: str, error_kind: str = TRANSIENT):
    super().__init__(message)
    self.error_kind = error_kind


def new_worker_id() -> str:
  """Identifiant de worker : hostname non fiable en conteneur (plusieurs
  replicas peuvent partager le même nom court) — un uuid court suffit, il
  n'est jamais relu pour autre chose que du diagnostic (locked_by)."""
  import socket
  return f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class TaskLease:
  """Jeton de possession d'une tâche pour l'exécution en cours — toute
  écriture métier déclenchée par cette exécution doit pouvoir être retracée
  à CE lease_token précis (brief phase A, point 1)."""
  task_id: str
  worker_id: str
  lease_token: int


async def enqueue_task(
  task_type: str, queue_name: str, user_id: str, payload: dict,
  related_entity_type: Optional[str] = None, related_entity_id: Optional[str] = None,
  max_attempts: int = 3, priority: int = 0,
) -> str:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        INSERT INTO orphee_tasks
          (task_type, queue_name, user_id, payload, related_entity_type, related_entity_id, max_attempts, priority)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (task_type, queue_name, user_id, Jsonb(payload), related_entity_type, related_entity_id, max_attempts, priority),
      )
      row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def claim_next_task(
  queue_name: str, worker_id: str, lease_seconds: int, max_concurrent_per_user: int,
) -> Optional[dict]:
  """SKIP LOCKED + équité par utilisateur (brief phase A, point 4) : parmi
  les tâches `queued` dont le run_at est passé, on exclut d'abord celles
  d'un utilisateur déjà au plafond de tâches `leased`/`running` (plafond
  dur, pas qu'un tri), puis on favorise l'utilisateur ayant le moins de
  tâches en cours — un utilisateur avec 10 tâches ne fait jamais attendre
  un autre qui n'en a qu'une derrière lui."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        WITH running_counts AS (
          SELECT user_id, count(*) AS n FROM orphee_tasks
          WHERE status IN ('leased', 'running')
          GROUP BY user_id
        ),
        candidate AS (
          SELECT t.id FROM orphee_tasks t
          LEFT JOIN running_counts rc ON rc.user_id = t.user_id
          WHERE t.status = 'queued' AND t.queue_name = %(queue)s AND t.run_at <= now()
            AND coalesce(rc.n, 0) < %(max_per_user)s
          ORDER BY coalesce(rc.n, 0) ASC, t.priority DESC, t.created_at ASC
          FOR UPDATE SKIP LOCKED
          LIMIT 1
        )
        UPDATE orphee_tasks t SET
          status = 'leased',
          locked_by = %(worker_id)s,
          lease_token = t.lease_token + 1,
          leased_until = now() + make_interval(secs => %(lease_seconds)s),
          last_heartbeat_at = now(),
          started_at = coalesce(t.started_at, now()),
          attempt = t.attempt + 1,
          updated_at = now()
        FROM candidate WHERE t.id = candidate.id
        RETURNING t.*
        """,
        {
          "queue": queue_name, "worker_id": worker_id, "lease_seconds": lease_seconds,
          "max_per_user": max_concurrent_per_user,
        },
      )
      row = await cur.fetchone()
    await conn.commit()
  return dict(row) if row else None


async def mark_running(task_id: str, worker_id: str, lease_token: int) -> bool:
  return await _fenced_update(task_id, worker_id, lease_token, "status = 'running'")


async def complete_task(lease: TaskLease, result: Optional[dict] = None) -> bool:
  """Marque la tâche terminée avec succès — fencé : si un autre worker l'a
  reprise depuis (lease_token différent), cette écriture est un no-op et
  l'appelant ne doit déclencher AUCUN effet métier derrière (brief phase A,
  point 1)."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token,
    "status = 'done', result = %(result)s, finished_at = now()",
    {"result": Jsonb(result) if result is not None else None},
  )


def compute_backoff_seconds(
  attempt: int, base: float = RETRY_BACKOFF_BASE_SECONDS, max_backoff: float = RETRY_BACKOFF_MAX_SECONDS,
  jitter_ratio: float = RETRY_BACKOFF_JITTER_RATIO,
) -> float:
  """Backoff exponentiel avec jitter (brief phase B, tâche 2, 2026-11-18) :
  base * 2^(attempt-1), borné par `max_backoff`, plus un jitter aléatoire
  (± jitter_ratio) pour qu'un lot de tâches tombées en échec au même
  instant ne retente pas toutes exactement ensemble (effet de troupeau).
  Une perte de worker (reaper) n'appelle JAMAIS cette fonction — elle
  remet en file avec run_at=now(), sans délai (brief tâche 2 : "une perte
  de worker n'ajoute pas de backoff")."""
  exponential = min(base * (2 ** max(0, attempt - 1)), max_backoff)
  jitter = exponential * jitter_ratio
  return max(0.0, exponential + random.uniform(-jitter, jitter))


async def fail_task(
  lease: TaskLease, error: str, error_kind: str, backoff_seconds: Optional[float] = None,
) -> bool:
  """Classe l'échec (brief phase A, point 1) : transitoire et tentatives
  restantes -> remise en file avec délai (backoff exponentiel + jitter par
  défaut, brief phase B tâche 2 — un délai explicite reste possible pour un
  cas précis) ; sinon échec terminal. Fencé comme complete_task."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT attempt, max_attempts FROM orphee_tasks WHERE id = %s", (lease.task_id,),
      )
      row = await cur.fetchone()
      if row is None:
        return False
      can_retry = error_kind == TRANSIENT and row["attempt"] < row["max_attempts"]
      delay = backoff_seconds if backoff_seconds is not None else compute_backoff_seconds(row["attempt"])

      if can_retry:
        await cur.execute(
          """
          UPDATE orphee_tasks SET
            status = 'queued', locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL,
            run_at = now() + make_interval(secs => %s), error = %s, error_kind = %s, updated_at = now()
          WHERE id = %s AND locked_by = %s AND lease_token = %s
          RETURNING id
          """,
          (delay, error, error_kind, lease.task_id, lease.worker_id, lease.lease_token),
        )
      else:
        await cur.execute(
          """
          UPDATE orphee_tasks SET
            status = 'failed', error = %s, error_kind = %s, finished_at = now(), updated_at = now()
          WHERE id = %s AND locked_by = %s AND lease_token = %s
          RETURNING id
          """,
          (error, error_kind, lease.task_id, lease.worker_id, lease.lease_token),
        )
      ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def release_task(lease: TaskLease) -> bool:
  """Rend le bail volontairement, sans marquer d'échec (arrêt propre d'un
  worker, brief phase A, point 5) — remise en 'queued' immédiate, reprise
  par étape au prochain claim (clipper_store a déjà persisté ce qui est fait)."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token,
    "status = 'queued', locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL",
  )


async def mark_forced_step_done(task_id: str, step: str) -> None:
  """Persiste qu'une étape forcée (force=true) a déjà tourné pour CETTE
  tâche — une reprise ultérieure de la même tâche (échec transitoire
  relancé, ou après mort du worker) ne doit plus la forcer (brief phase A,
  point 2)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      """
      UPDATE orphee_tasks SET forced_steps_done = array_append(forced_steps_done, %s), updated_at = now()
      WHERE id = %s AND NOT (%s = ANY(forced_steps_done))
      """,
      (step, task_id, step),
    )
    await conn.commit()


async def update_progress(task_id: str, worker_id: str, lease_token: int, progress: dict) -> bool:
  return await _fenced_update(
    task_id, worker_id, lease_token, "progress = %(progress)s", {"progress": Jsonb(progress)},
  )


class ProgressReporter:
  """Écriture de progression à débit limité (brief, suite tâche 6,
  2026-11-18) — pensé pour être appelé très souvent (ex. à chaque ligne de
  sortie yt-dlp/ffmpeg) sans inonder la base : n'écrit RÉELLEMENT qu'au
  plus une fois toutes les `min_interval_seconds`, le dernier appel "gagne"
  (pas de file d'attente). Générique, réutilisable par N'IMPORTE QUEL type
  de tâche (pas seulement le téléchargement) — job_store.py l'utilise pour
  refléter la progression des jobs sur la file sans changer la signature
  de chaque fonction de pipeline (yt_dlp.download, montage/renderer.py...)."""
  def __init__(self, lease: TaskLease, min_interval_seconds: float = 1.5):
    self.lease = lease
    self.min_interval_seconds = min_interval_seconds
    self._last_write = 0.0

  def report_soon(self, progress: dict) -> None:
    """Non bloquant — programme l'écriture sur la boucle asyncio en cours,
    jamais attendue par l'appelant (best-effort : un hoquet DB ici ne doit
    jamais faire échouer le vrai travail en cours)."""
    now = time.monotonic()
    if now - self._last_write < self.min_interval_seconds:
      return
    self._last_write = now
    try:
      asyncio.get_running_loop().create_task(self._write(progress))
    except RuntimeError:
      pass  # pas de boucle asyncio en cours — ne devrait pas arriver ici

  async def _write(self, progress: dict) -> None:
    try:
      await update_progress(self.lease.task_id, self.lease.worker_id, self.lease.lease_token, progress)
    except Exception as e:
      print(f"[task_queue] écriture de progression échouée task={self.lease.task_id} : {e}")


async def mark_cancelled(lease: TaskLease) -> bool:
  """Annulation RÉELLE demandée par l'utilisateur (brief, suite tâche 6,
  2026-11-18) — distincte de release_task (arrêt propre du worker, remise
  en file pour reprise) : ici la tâche s'arrête pour de bon, jamais reprise."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token, "status = 'cancelled', finished_at = now()",
  )


async def cancel_task(task_id: str) -> bool:
  """Demande d'annulation — posée par l'API, lue par le worker qui possède
  la tâche (process potentiellement différent, d'où la colonne plutôt qu'un
  set en mémoire comme l'ancien job_store, brief phase A)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "UPDATE orphee_tasks SET cancel_requested = true, updated_at = now() "
        "WHERE id = %s AND status IN ('queued', 'leased', 'running') RETURNING id",
        (task_id,),
      )
      ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def get_task(task_id: str) -> Optional[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_tasks WHERE id = %s", (task_id,))
      row = await cur.fetchone()
  return dict(row) if row else None


async def get_latest_task_for_entity(related_entity_type: str, related_entity_id: str) -> Optional[dict]:
  """Dernière tâche de file liée à cette entité métier (ex. une source
  clipper a une tâche par création/retry, chacune sa propre ligne) — pour
  exposer l'état RÉEL de l'ordonnancement (en file/pris par un worker/
  tentative n sur m), que `clipper_store` ne connaît pas (brief tâche 1,
  2026-11-18 — les scripts affichaient un statut trompeur sans ça)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_tasks WHERE related_entity_type = %s AND related_entity_id = %s "
        "ORDER BY created_at DESC LIMIT 1",
        (related_entity_type, related_entity_id),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def queue_position(task_id: str) -> Optional[int]:
  """Rang (1-based) parmi les tâches `queued` de la même file, triées comme
  le dequeue — None si la tâche n'est plus en attente (déjà prise/terminée)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        WITH ranked AS (
          SELECT id, row_number() OVER (ORDER BY priority DESC, created_at ASC) AS rank
          FROM orphee_tasks t
          WHERE status = 'queued' AND queue_name = (SELECT queue_name FROM orphee_tasks WHERE id = %s)
        )
        SELECT rank FROM ranked WHERE id = %s
        """,
        (task_id, task_id),
      )
      row = await cur.fetchone()
  return int(row["rank"]) if row else None


async def reap_stalled_tasks(worker_id_for_log: str) -> int:
  """Reprend les tâches dont le bail a expiré sans heartbeat récent (worker
  mort/gelé, brief phase A, point 1).

  Volontairement SANS verrou d'exclusivité entre workers (ancienne version :
  pg_try_advisory_lock) — incident réel (2026-11-18) : un worker tué
  (docker kill -9) pendant son propre appel au reaper laisse sa connexion
  mourir de façon non propre, et PostgreSQL continue de considérer la
  session (et donc le verrou) vivante jusqu'à détecter lui-même la
  déconnexion — délai non borné, observé à 441s au lieu des <120s attendus.
  Le verrou protégeait contre un faux problème : cet UPDATE est déjà
  idempotent et sûr en concurrence (son WHERE ne sélectionne que des
  tâches dont le bail a RÉELLEMENT expiré ; si deux workers l'exécutent au
  même instant, le second ne trouve simplement plus rien à mettre à jour).
  Retourne le nombre de tâches reprises (requeue) ou échouées définitivement."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_tasks SET
          status = CASE WHEN attempt < max_attempts THEN 'queued' ELSE 'failed' END,
          locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL,
          run_at = CASE WHEN attempt < max_attempts THEN now() ELSE run_at END,
          error = 'Worker disparu (bail expiré sans heartbeat).',
          error_kind = 'transient',
          finished_at = CASE WHEN attempt >= max_attempts THEN now() ELSE NULL END,
          updated_at = now()
        WHERE status IN ('leased', 'running') AND leased_until < now()
        RETURNING id
        """,
      )
      reaped = await cur.fetchall()
    await conn.commit()
  if reaped:
    print(f"[task_queue] reaper({worker_id_for_log}) : {len(reaped)} tâche(s) reprise(s)/échouée(s) (bail expiré)")
  return len(reaped)


async def _fenced_update(
  task_id: str, worker_id: str, lease_token: int, set_clause: str, extra_params: Optional[dict] = None,
) -> bool:
  params = dict(extra_params or {})
  params.update({"task_id": task_id, "worker_id": worker_id, "lease_token": lease_token})
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"UPDATE orphee_tasks SET {set_clause}, updated_at = now() "
        f"WHERE id = %(task_id)s AND locked_by = %(worker_id)s AND lease_token = %(lease_token)s "
        f"RETURNING id",
        params,
      )
      ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


# ── Heartbeat (brief phase A, point 1) ──────────────────────────────────────
#
# Thread dédié, PAS une tâche asyncio : un appel bloquant resté sur la boucle
# de la tâche (SDK synchrone, calcul CPU) ne doit jamais pouvoir geler aussi
# le heartbeat — ce sont deux fils d'exécution indépendants. Chaque tick
# ouvre sa propre connexion synchrone, courte et avec timeout, plutôt qu'une
# connexion longue qui pourrait elle-même se retrouver bloquée.

class LeaseHeartbeat:
  def __init__(self, lease: TaskLease, heartbeat_seconds: float, lease_seconds: float):
    self.lease = lease
    self.heartbeat_seconds = heartbeat_seconds
    self.lease_seconds = lease_seconds
    self.lost = threading.Event()
    # Brief, suite tâche 6, 2026-11-18 : détection d'une annulation
    # utilisateur (orphee_tasks.cancel_requested) via LE HEARTBEAT —
    # même connexion, même cadence, pas un sondage séparé.
    self.cancel_requested = threading.Event()
    self._stop = threading.Event()
    self._lease_deadline = time.monotonic() + lease_seconds
    self._thread = threading.Thread(target=self._run, daemon=True, name=f"heartbeat-{lease.task_id[:8]}")

  def start(self) -> "LeaseHeartbeat":
    self._thread.start()
    return self

  def stop(self) -> None:
    """Arrêt normal (tâche terminée par CE worker) — pas une perte de bail."""
    self._stop.set()
    self._thread.join(timeout=self.heartbeat_seconds + 5)

  def _run(self) -> None:
    while not self._stop.is_set():
      if self._stop.wait(self.heartbeat_seconds):
        return
      if time.monotonic() > self._lease_deadline:
        # Pas de heartbeat réussi depuis plus longtemps que le bail lui-même
        # ne peut tolérer : un autre worker a pu légitimement reprendre la
        # tâche côté base. On ne retente même pas, on déclare la perte tout
        # de suite (voir checkpoint ci-dessous, lu par la tâche principale).
        self.lost.set()
        return
      try:
        ok, cancel_requested = _heartbeat_sync_with_cancel_check(self.lease, self.lease_seconds)
        if ok:
          self._lease_deadline = time.monotonic() + self.lease_seconds
          if cancel_requested:
            self.cancel_requested.set()
        else:
          # 0 ligne affectée : locked_by/lease_token ne correspondent plus,
          # un autre worker possède déjà la tâche — perte immédiate, pas la
          # peine d'attendre l'expiration du délai local.
          self.lost.set()
          return
      except Exception as e:
        # Blip DB transitoire : on ne déclare pas perdu tant que le bail
        # connu côté base n'est pas réellement dépassé (voir deadline
        # ci-dessus) — mais on le logue, un échec répété doit être visible.
        print(f"[task_queue] heartbeat task={self.lease.task_id} échec transitoire : {e}")


class TaskRequeueWithoutAttempt(Exception):
  """Un handler lève ceci pour signaler une contention passagère — PAS un
  échec de la tâche (brief phase B, tâche 2, 2026-11-18) : aucun créneau de
  ressource libre, ou disjoncteur ouvert. Le worker (voir worker.py)
  traduit ça en requeue_without_consuming_attempt plutôt qu'en fail_task,
  pour ne jamais faire payer à la tâche une contention qui ne vient pas
  d'elle."""
  def __init__(self, reason: str, retry_delay_seconds: float):
    super().__init__(reason)
    self.retry_delay_seconds = retry_delay_seconds


async def requeue_without_consuming_attempt(lease: TaskLease, delay_seconds: float) -> bool:
  """Remet en file SANS compter de tentative (brief phase B, tâche 2) —
  annule l'incrément d'`attempt` fait par claim_next_task, puisque cette
  exécution n'a jamais vraiment commencé le travail (bloquée par de la
  contention sur une ressource partagée, pas un échec)."""
  return await _fenced_update(
    lease.task_id, lease.worker_id, lease.lease_token,
    "status = 'queued', locked_by = NULL, leased_until = NULL, last_heartbeat_at = NULL, "
    "attempt = attempt - 1, run_at = now() + make_interval(secs => %(delay)s)",
    {"delay": delay_seconds},
  )


# ── Créneaux de ressources globaux (brief phase B, tâche 2, 2026-11-18) —
# limitent la concurrence RÉELLE sur une ressource partagée (Pi résidentiel,
# Gemini, CPU ffmpeg, transcription), tous workers confondus, indépendamment
# du nombre de workers/slots asyncio par process. Acquisition par FOR UPDATE
# SKIP LOCKED (même motif que claim_next_task) ; libération fencée par
# (task_id, lease_token) pour qu'un bail périmé ne puisse jamais libérer le
# créneau d'un autre. ───────────────────────────────────────────────────────

async def ensure_resource_slots(resource_name: str, capacity: int) -> None:
  """Fait correspondre le nombre de créneaux de `resource_name` à
  `capacity` — ajoute les lignes manquantes, retire les excédentaires
  LIBRES seulement (jamais un créneau occupé : il se libère normalement à
  la fin de son utilisation). Appelé au démarrage du worker."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT count(*) AS n FROM orphee_task_resource_slots WHERE resource_name = %s", (resource_name,),
      )
      current = (await cur.fetchone())["n"]
      if current < capacity:
        for slot_index in range(current, capacity):
          await cur.execute(
            "INSERT INTO orphee_task_resource_slots (resource_name, slot_index) VALUES (%s, %s) "
            "ON CONFLICT (resource_name, slot_index) DO NOTHING",
            (resource_name, slot_index),
          )
      elif current > capacity:
        await cur.execute(
          "DELETE FROM orphee_task_resource_slots WHERE resource_name = %s AND held_by_task_id IS NULL AND slot_index >= %s",
          (resource_name, capacity),
        )
    await conn.commit()


async def acquire_resource_slot(resource_name: str, lease: TaskLease) -> bool:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    cur = await conn.execute(
      """
      UPDATE orphee_task_resource_slots
      SET held_by_task_id = %(task_id)s, held_by_worker_id = %(worker_id)s,
          held_by_lease_token = %(lease_token)s, acquired_at = now()
      WHERE (resource_name, slot_index) IN (
        SELECT resource_name, slot_index FROM orphee_task_resource_slots
        WHERE resource_name = %(resource)s AND held_by_task_id IS NULL
        ORDER BY slot_index LIMIT 1
        FOR UPDATE SKIP LOCKED
      )
      RETURNING slot_index
      """,
      {
        "resource": resource_name, "task_id": lease.task_id,
        "worker_id": lease.worker_id, "lease_token": lease.lease_token,
      },
    )
    ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def release_resource_slot(resource_name: str, lease: TaskLease) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      """
      UPDATE orphee_task_resource_slots
      SET held_by_task_id = NULL, held_by_worker_id = NULL, held_by_lease_token = NULL, acquired_at = NULL
      WHERE resource_name = %(resource)s AND held_by_task_id = %(task_id)s AND held_by_lease_token = %(lease_token)s
      """,
      {"resource": resource_name, "task_id": lease.task_id, "lease_token": lease.lease_token},
    )
    await conn.commit()


async def release_orphaned_resource_slots() -> int:
  """Libère les créneaux tenus par une tâche qui n'est plus 'leased'/
  'running' sous CE lease_token précis (reprise par un autre worker, ou
  déjà terminée) — appelé par le reaper, même esprit que
  reap_stalled_tasks (brief phase B, tâche 2)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        UPDATE orphee_task_resource_slots s
        SET held_by_task_id = NULL, held_by_worker_id = NULL, held_by_lease_token = NULL, acquired_at = NULL
        WHERE s.held_by_task_id IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM orphee_tasks t
          WHERE t.id = s.held_by_task_id AND t.lease_token = s.held_by_lease_token AND t.status IN ('leased', 'running')
        )
        RETURNING resource_name
        """,
      )
      released = await cur.fetchall()
    await conn.commit()
  return len(released)


@asynccontextmanager
async def resource_slot(resource_name: str, lease: TaskLease, retry_seconds: float):
  """Attend un créneau libre de `resource_name` (en sondant toutes les
  `retry_seconds`) puis le tient pour la durée du bloc `async with` — jamais
  plus de tâches simultanées sur la ressource que de créneaux, tous workers
  confondus (brief phase B, tâche 2, 2026-11-18). Pas encore appelé par le
  pipeline existant (voir commentaire au-dessus de RESOURCE_PI_DOWNLOAD) —
  prêt pour les futurs types de tâche à ressource unique."""
  while not await acquire_resource_slot(resource_name, lease):
    await asyncio.sleep(retry_seconds)
  try:
    yield
  finally:
    await release_resource_slot(resource_name, lease)


async def get_resource_slots_summary() -> list[dict]:
  """Occupation par ressource — admin seulement (brief phase B, tâche 2)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT resource_name, count(*) AS capacity, count(held_by_task_id) AS held
        FROM orphee_task_resource_slots GROUP BY resource_name ORDER BY resource_name
        """,
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


# ── Disjoncteur (brief phase B, tâche 2, 2026-11-18) — état persisté en
# base, partagé par tous les workers. closed -> open après N échecs
# consécutifs ; open -> half_open après un délai ; half_open -> closed sur
# succès de la sonde, ou open de nouveau sur son échec. ─────────────────────

async def circuit_breaker_record_failure(resource_name: str) -> dict:
  """Incrémente les échecs consécutifs, ouvre le circuit si le seuil est
  atteint (ou si l'échec vient de la sonde en demi-ouvert, qui referme
  immédiatement sans attendre d'accumuler à nouveau le seuil complet).
  Retourne l'état à jour, avec `just_opened` pour décider d'une alerte."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES (%s) ON CONFLICT (resource_name) DO NOTHING",
        (resource_name,),
      )
      await cur.execute("SELECT * FROM orphee_circuit_breaker_state WHERE resource_name = %s FOR UPDATE", (resource_name,))
      row = await cur.fetchone()
      new_failures = row["consecutive_failures"] + 1
      was_open = row["state"] == "open"
      if row["state"] == "half_open" or new_failures >= PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD:
        await cur.execute(
          """
          UPDATE orphee_circuit_breaker_state SET
            state = 'open', consecutive_failures = %s, opened_at = now(), half_open_probe_task_id = NULL, updated_at = now()
          WHERE resource_name = %s RETURNING *
          """,
          (new_failures, resource_name),
        )
      else:
        await cur.execute(
          "UPDATE orphee_circuit_breaker_state SET consecutive_failures = %s, updated_at = now() "
          "WHERE resource_name = %s RETURNING *",
          (new_failures, resource_name),
        )
      updated = dict(await cur.fetchone())
    await conn.commit()
  updated["just_opened"] = updated["state"] == "open" and not was_open
  return updated


async def circuit_breaker_record_success(resource_name: str) -> None:
  """Une réussite referme le circuit (notamment la sonde en demi-ouvert) et
  remet les échecs consécutifs à zéro."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    await conn.execute(
      "INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES (%s) ON CONFLICT (resource_name) DO NOTHING",
      (resource_name,),
    )
    await conn.execute(
      "UPDATE orphee_circuit_breaker_state SET state = 'closed', consecutive_failures = 0, opened_at = NULL, "
      "half_open_probe_task_id = NULL, updated_at = now() WHERE resource_name = %s",
      (resource_name,),
    )
    await conn.commit()


async def circuit_breaker_may_proceed(resource_name: str, lease: TaskLease) -> bool:
  """True si cette tâche peut utiliser la ressource : circuit fermé, ou
  demi-ouvert ET cette tâche devient LA sonde unique (fencé par l'UPDATE
  conditionnel ci-dessous — une seule tâche peut gagner la course)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "INSERT INTO orphee_circuit_breaker_state (resource_name) VALUES (%s) ON CONFLICT (resource_name) DO NOTHING",
        (resource_name,),
      )
      await cur.execute("SELECT * FROM orphee_circuit_breaker_state WHERE resource_name = %s FOR UPDATE", (resource_name,))
      row = await cur.fetchone()

      if row["state"] == "closed":
        await conn.commit()
        return True

      if row["state"] == "open":
        elapsed = (datetime.now(timezone.utc) - row["opened_at"]).total_seconds() if row["opened_at"] else 0
        if elapsed < PI_CIRCUIT_BREAKER_OPEN_SECONDS:
          await conn.commit()
          return False
        # Délai écoulé -> demi-ouvert, cette tâche devient la sonde unique.
        await cur.execute(
          "UPDATE orphee_circuit_breaker_state SET state = 'half_open', half_open_probe_task_id = %s, updated_at = now() "
          "WHERE resource_name = %s AND state = 'open' RETURNING half_open_probe_task_id",
          (lease.task_id, resource_name),
        )
        won = await cur.fetchone()
        await conn.commit()
        # half_open_probe_task_id est un UUID côté base : comparer avec
        # lease.task_id (str) sans str() ici serait TOUJOURS False (bug
        # constaté, brief phase B, tâche 2, 2026-11-18).
        return bool(won) and str(won["half_open_probe_task_id"]) == lease.task_id

      # half_open : seule la tâche déjà désignée sonde peut passer.
      await conn.commit()
      return row["half_open_probe_task_id"] is not None and str(row["half_open_probe_task_id"]) == lease.task_id


async def get_circuit_breaker_state(resource_name: str) -> Optional[dict]:
  """Admin seulement (brief phase B, tâche 2)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_circuit_breaker_state WHERE resource_name = %s", (resource_name,))
      row = await cur.fetchone()
  return dict(row) if row else None


async def circuit_breaker_should_alert(resource_name: str, dedup_seconds: float) -> bool:
  """True si une alerte admin doit partir MAINTENANT pour cette ouverture —
  pose last_alert_at dans la même opération (fencé par le filtre sur
  last_alert_at, pas de double alerte même si deux workers detectent
  l'ouverture en même temps). Un seul mail par ouverture, pas un par tâche
  repoussée (brief phase B, tâche 2)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row, **_KEEPALIVE_KWARGS) as conn:
    cur = await conn.execute(
      """
      UPDATE orphee_circuit_breaker_state
      SET last_alert_at = now()
      WHERE resource_name = %(resource)s
        AND (last_alert_at IS NULL OR last_alert_at < now() - make_interval(secs => %(dedup)s))
      RETURNING resource_name
      """,
      {"resource": resource_name, "dedup": dedup_seconds},
    )
    sent = (await cur.fetchone()) is not None
    await conn.commit()
  return sent


def _heartbeat_sync(lease: TaskLease, lease_seconds: float) -> bool:
  """Connexion SYNCHRONE volontaire (pas psycopg.AsyncConnection) : ce code
  tourne dans un thread dédié, indépendant de la boucle asyncio de la tâche
  (brief phase A, point 1)."""
  with psycopg.connect(DATABASE_URL, connect_timeout=5, autocommit=True, **_KEEPALIVE_KWARGS) as conn:
    with conn.cursor() as cur:
      cur.execute(
        "UPDATE orphee_tasks SET last_heartbeat_at = now(), "
        "leased_until = now() + make_interval(secs => %s), updated_at = now() "
        "WHERE id = %s AND locked_by = %s AND lease_token = %s RETURNING id",
        (lease_seconds, lease.task_id, lease.worker_id, lease.lease_token),
      )
      return cur.fetchone() is not None


def _heartbeat_sync_with_cancel_check(lease: TaskLease, lease_seconds: float) -> tuple[bool, bool]:
  """Comme _heartbeat_sync, mais relit aussi cancel_requested dans la MÊME
  requête (brief, suite tâche 6, 2026-11-18) — (bail_renouvelé, annulation_demandée)."""
  with psycopg.connect(DATABASE_URL, connect_timeout=5, autocommit=True, **_KEEPALIVE_KWARGS) as conn:
    with conn.cursor() as cur:
      cur.execute(
        "UPDATE orphee_tasks SET last_heartbeat_at = now(), "
        "leased_until = now() + make_interval(secs => %s), updated_at = now() "
        "WHERE id = %s AND locked_by = %s AND lease_token = %s RETURNING cancel_requested",
        (lease_seconds, lease.task_id, lease.worker_id, lease.lease_token),
      )
      row = cur.fetchone()
      if row is None:
        return False, False
      return True, bool(row[0])
