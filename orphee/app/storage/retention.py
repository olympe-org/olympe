"""Rétention des fichiers : quoi supprimer, quand, et comment le marquer en
base. Les données ne sont JAMAIS supprimées : un fichier supprimé marque sa
ligne (date + raison), elle reste dans l'historique.

Chaque `purge_*` accepte `dry_run` (rien n'est supprimé, le résultat dit ce
qui le serait) ; le nettoyeur périodique (cleaner.py), la purge d'urgence
(seuils disque) et les purges manuelles admin (routers/admin_storage.py)
partagent ces mêmes fonctions — une seule définition de « ce qui est
supprimable » et de « ce qui est en cours d'utilisation »."""
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..pg import fetch_all, fetch_one
from . import fsops, paths

ACTIVE_TASK_STATUSES = ("queued", "leased", "running")
TERMINAL_FAILED_TASK_STATUSES = ("failed", "cancelled")
# Un fichier lu par l'utilisateur il y a moins longtemps n'est jamais supprimé
# (téléchargement d'un rendu en cours, lecture progressive).
DOWNLOAD_PROTECTION_MINUTES = 15

# Raisons (journalisées et stockées en base).
REASON_EXPIRED = "expired"
REASON_EMERGENCY = "disk_pressure"
REASON_ADMIN = "admin_purge"
REASON_NO_MOMENTS = "no_moments"
REASON_ORPHAN = "orphan"


@dataclass
class PurgeItem:
  kind: str                 # source_files | render | tmp | orphan
  entity_id: str
  path: str
  bytes: int
  reason: str


@dataclass
class PurgeResult:
  dry_run: bool
  items: list[PurgeItem] = field(default_factory=list)
  failures: list[str] = field(default_factory=list)

  @property
  def freed_bytes(self) -> int:
    return sum(item.bytes for item in self.items)

  def merge(self, other: "PurgeResult") -> "PurgeResult":
    self.items += other.items
    self.failures += other.failures
    return self

  def as_dict(self) -> dict:
    return {
      "dry_run": self.dry_run, "freed_bytes": self.freed_bytes, "count": len(self.items),
      "failures": self.failures,
      "items": [{"kind": i.kind, "id": i.entity_id, "path": i.path, "bytes": i.bytes, "reason": i.reason}
                for i in self.items],
    }


def _now() -> datetime:
  return datetime.now(timezone.utc)


# ── Sources : proxy 720p, audio, 360p ───────────────────────────────────────

async def touch_source(source_id: str) -> None:
  """Enregistre une lecture (lecteur, éditeur, transcription, aperçu) : le
  proxy et l'audio sont gardés 48 h à partir d'ici."""
  await fetch_one("UPDATE orphee_clipper_sources SET last_accessed_at = now() WHERE id = %s RETURNING id", (source_id,))


_NO_ACTIVE_TASK = """
  NOT EXISTS (
    SELECT 1 FROM orphee_tasks t
    WHERE t.status IN ('queued', 'leased', 'running')
      AND (t.related_entity_id = s.id
           OR t.related_entity_id IN (SELECT m.id FROM orphee_clipper_moments m WHERE m.source_id = s.id))
  )"""


async def find_expirable_sources(ttl_hours: float, source_id: Optional[str] = None, limit: Optional[int] = None) -> list[dict]:
  """Sources dont les fichiers vidéo peuvent être supprimés : analyse
  terminée (ou échouée/annulée), aucune tâche en cours sur elle ni sur ses
  contenus, dernier accès plus vieux que `ttl_hours` (0 = sans condition de
  durée). Les plus anciennement consultées d'abord."""
  rows = await fetch_all(
    f"""
    SELECT s.id, s.user_id, coalesce(s.last_accessed_at, s.updated_at) AS last_access
    FROM orphee_clipper_sources s
    WHERE s.purged_at IS NULL
      AND s.status IN ('analyzed', 'failed', 'cancelled', 'expired')
      AND (%(source)s::uuid IS NULL OR s.id = %(source)s::uuid)
      AND coalesce(s.last_accessed_at, s.updated_at) < now() - make_interval(secs => %(ttl)s)
      AND {_NO_ACTIVE_TASK}
    ORDER BY last_access ASC
    LIMIT %(limit)s
    """,
    {"source": source_id, "ttl": ttl_hours * 3600, "limit": limit},
  )
  return rows


async def find_purged_with_files() -> list[dict]:
  """Sources déjà marquées « fichiers supprimés » dont des fichiers vidéo sont
  pourtant encore sur disque (suppression interrompue, fichiers déplacés après
  coup…) : le prochain passage les supprime vraiment. Auto-réparation."""
  root = paths.sources_root()
  if not os.path.isdir(root):
    return []
  names = [n for n in os.listdir(root) if _video_files(n)]
  if not names:
    return []
  return await fetch_all(
    f"SELECT s.id FROM orphee_clipper_sources s WHERE s.purged_at IS NOT NULL AND s.id::text = ANY(%s) AND {_NO_ACTIVE_TASK}",
    (names,),
  )


def _video_files(source_id: str) -> list[str]:
  """Tout le contenu du dossier d'une source SAUF les miniatures (minuscules,
  gardées tant que la source existe : le fichier supprimé doit pouvoir être
  recréé, une miniature non)."""
  directory = paths.source_dir(source_id)
  if not os.path.isdir(directory):
    return []
  return [os.path.join(directory, name) for name in sorted(os.listdir(directory)) if name != paths.THUMBNAILS_DIRNAME]


async def purge_source_files(rows: list[dict], reason: str, dry_run: bool = False) -> PurgeResult:
  result = PurgeResult(dry_run)
  for row in rows:
    source_id = str(row["id"])
    entries = _video_files(source_id)
    size = sum(fsops.path_size(p) for p in entries)
    result.items.append(PurgeItem("source_files", source_id, paths.source_dir(source_id), size, reason))
    if dry_run:
      continue
    try:
      for entry in entries:
        fsops.delete_path(entry, f"source {source_id} : {reason}")
    except OSError as e:
      result.items.pop()
      result.failures.append(f"source {source_id} : {e}")
      continue  # `purged_at` seulement si TOUT a été supprimé (le prochain passage retentera)
    await mark_source_files_deleted(source_id, reason)
  return result


async def mark_source_files_deleted(source_id: str, reason: str) -> None:
  await fetch_one(
    """
    UPDATE orphee_clipper_sources
    SET purged_at = now(), purged_reason = %s, restore_requested_at = NULL,
        proxy_path = NULL, audio_path = NULL, lowres_path = NULL, raw_path = NULL
    WHERE id = %s RETURNING id
    """,
    (reason, source_id),
  )


async def mark_source_files_restored(source_id: str, proxy: str, audio: Optional[str]) -> None:
  await fetch_one(
    """
    UPDATE orphee_clipper_sources
    SET purged_at = NULL, purged_reason = NULL, restore_requested_at = NULL, last_accessed_at = now(),
        proxy_path = %s, audio_path = %s
    WHERE id = %s RETURNING id
    """,
    (proxy, audio, source_id),
  )


def source_files_state(row: dict) -> str:
  """ready : fichiers présents · expired : supprimés (retéléchargeables) ·
  preparing : retéléchargement demandé et en cours."""
  if row.get("purged_at") is None:
    return "ready"
  return "preparing" if row.get("restore_requested_at") is not None else "expired"


async def request_restore(source_id: str) -> bool:
  """Marque la demande de restauration ; True pour le SEUL appelant qui doit
  mettre la tâche en file (plusieurs requêtes simultanées : un seul gagne)."""
  row = await fetch_one(
    """
    UPDATE orphee_clipper_sources SET restore_requested_at = now()
    WHERE id = %s AND purged_at IS NOT NULL AND restore_requested_at IS NULL RETURNING id
    """,
    (source_id,),
  )
  return row is not None


async def clear_restore_request(source_id: str) -> None:
  await fetch_one("UPDATE orphee_clipper_sources SET restore_requested_at = NULL WHERE id = %s RETURNING id", (source_id,))


# ── Rendus finaux ────────────────────────────────────────────────────────────

async def find_expired_renders(ttl_days: float, user_id: Optional[str] = None, only_before_age_hours: float = 0.0,
                               limit: Optional[int] = None, include_pinned: bool = False) -> list[dict]:
  """Renders whose file is still there and older than `ttl_days` (0 = no age condition), never newer than
  `only_before_age_hours`, never being read by the user right now. Closest to expiry first.

  A PINNED video never expires and is never evicted: it is excluded, unless `include_pinned` (an explicit
  admin purge of an account)."""
  return await fetch_all(
    """
    SELECT id, user_id, finished_at, file_size_bytes, title
    FROM orphee_montage_renders r
    WHERE r.status = 'done' AND r.file_state = 'available'
      AND (%(pinned)s OR r.pinned_at IS NULL)
      AND (%(user)s::uuid IS NULL OR r.user_id = %(user)s::uuid)
      AND r.finished_at < now() - make_interval(secs => %(ttl)s)
      AND r.finished_at < now() - make_interval(secs => %(min_age)s)
      AND (r.last_downloaded_at IS NULL OR r.last_downloaded_at < now() - make_interval(mins => %(protect)s))
    ORDER BY r.finished_at ASC
    LIMIT %(limit)s
    """,
    {"user": user_id, "ttl": ttl_days * 86400, "min_age": only_before_age_hours * 3600,
     "protect": DOWNLOAD_PROTECTION_MINUTES, "limit": limit, "pinned": include_pinned},
  )


async def purge_render_files(rows: list[dict], reason: str, state: str = "expired", dry_run: bool = False) -> PurgeResult:
  """Supprime le fichier vidéo d'un rendu (final.mp4) ; sa miniature, minuscule,
  reste pour que l'historique « Mes vidéos » garde son illustration.

  `state` : expired (30 jours / urgence / admin), evicted (quota),
  deleted (suppression par l'utilisateur)."""
  result = PurgeResult(dry_run)
  for row in rows:
    render_id = str(row["id"])
    video = paths.render_final_path(render_id)
    size = fsops.path_size(video)
    result.items.append(PurgeItem("render", render_id, video, size, reason))
    if dry_run:
      continue
    try:
      fsops.delete_path(video, f"rendu {render_id} ({state}) : {reason}")
    except OSError as e:
      result.items.pop()
      result.failures.append(f"rendu {render_id} : {e}")
      continue
    await mark_render_file_deleted(render_id, state, reason)
  return result


async def mark_render_file_deleted(render_id: str, state: str, reason: str) -> None:
  await fetch_one(
    """
    UPDATE orphee_montage_renders
    SET file_state = %s, file_deleted_at = now(), file_deleted_reason = %s, output_path = NULL, pinned_at = NULL
    WHERE id = %s RETURNING id
    """,
    (state, reason, render_id),
  )


async def touch_render_download(render_id: str) -> None:
  await fetch_one("UPDATE orphee_montage_renders SET last_downloaded_at = now() WHERE id = %s RETURNING id", (render_id,))


async def find_renders_to_notify(ttl_days: float, notice_days: float) -> list[dict]:
  """Rendus qui expirent dans moins de `notice_days` et n'ont pas encore été
  annoncés : un seul mail par vidéo, jamais deux."""
  return await fetch_all(
    """
    SELECT r.id, r.user_id, r.title, r.finished_at, r.finished_at + make_interval(secs => %(ttl)s) AS expires_at
    FROM orphee_montage_renders r
    WHERE r.status = 'done' AND r.file_state = 'available' AND r.expiry_notice_sent_at IS NULL AND r.pinned_at IS NULL
      AND r.finished_at + make_interval(secs => %(ttl)s) < now() + make_interval(secs => %(notice)s)
    ORDER BY r.user_id, r.finished_at
    """,
    {"ttl": ttl_days * 86400, "notice": notice_days * 86400},
  )


async def claim_expiry_notice(render_id: str) -> bool:
  """True une seule fois par rendu (le premier appelant gagne)."""
  row = await fetch_one(
    "UPDATE orphee_montage_renders SET expiry_notice_sent_at = now() WHERE id = %s AND expiry_notice_sent_at IS NULL RETURNING id",
    (render_id,),
  )
  return row is not None


def render_expires_at(render: dict, ttl_days: float) -> Optional[datetime]:
  finished = render.get("finished_at")
  return finished + timedelta(days=ttl_days) if finished else None


# ── Téléchargements simples (orphee_jobs) : même cycle de vie que les rendus ──
# 30 jours, mail J-3, quota/éviction, régénération. Les lignes du même schéma
# que les rendus (id, user_id, title, finished_at, file_size_bytes) passent par
# les mêmes chemins du nettoyeur et du quota.

async def find_expired_jobs(ttl_days: float, user_id: Optional[str] = None, only_before_age_hours: float = 0.0,
                            limit: Optional[int] = None, include_pinned: bool = False) -> list[dict]:
  """Équivalent de find_expired_renders pour les téléchargements simples."""
  return await fetch_all(
    """
    SELECT id, user_id, finished_at, file_size_bytes, title
    FROM orphee_jobs j
    WHERE j.status = 'done' AND j.file_state = 'available' AND j.finished_at IS NOT NULL
      AND (%(pinned)s OR j.pinned_at IS NULL)
      AND (%(user)s::uuid IS NULL OR j.user_id = %(user)s::uuid)
      AND j.finished_at < now() - make_interval(secs => %(ttl)s)
      AND j.finished_at < now() - make_interval(secs => %(min_age)s)
      AND (j.last_downloaded_at IS NULL OR j.last_downloaded_at < now() - make_interval(mins => %(protect)s))
    ORDER BY j.finished_at ASC
    LIMIT %(limit)s
    """,
    {"user": user_id, "ttl": ttl_days * 86400, "min_age": only_before_age_hours * 3600,
     "protect": DOWNLOAD_PROTECTION_MINUTES, "limit": limit, "pinned": include_pinned},
  )


async def list_available_jobs(user_id: str) -> list[dict]:
  """Finished downloads whose file is there, oldest first.

  Pinned ones are included (they count, but `pinned_at` lets callers never remove them)."""
  return await fetch_all(
    "SELECT id, user_id, title, finished_at, file_size_bytes, pinned_at FROM orphee_jobs "
    "WHERE user_id = %s AND status = 'done' AND file_state = 'available' ORDER BY finished_at ASC NULLS FIRST",
    (user_id,),
  )


async def purge_job_files(rows: list[dict], reason: str, state: str = "expired", dry_run: bool = False) -> PurgeResult:
  """Supprime le final.mp4 d'un téléchargement simple ; la ligne (titre, URL,
  extrait demandé) reste, de quoi le régénérer."""
  result = PurgeResult(dry_run)
  for row in rows:
    job_id = str(row["id"])
    video = paths.job_final_path(row["user_id"], job_id)
    size = fsops.path_size(video)
    result.items.append(PurgeItem("job", job_id, video, size, reason))
    if dry_run:
      continue
    try:
      fsops.delete_path(video, f"téléchargement {job_id} ({state}) : {reason}")
      try:
        os.rmdir(os.path.dirname(video))  # dossier du job, s'il est vide
      except OSError:
        pass
    except OSError as e:
      result.items.pop()
      result.failures.append(f"téléchargement {job_id} : {e}")
      continue
    await mark_job_file_deleted(job_id, state, reason)
  return result


async def mark_job_file_deleted(job_id: str, state: str, reason: str) -> None:
  await fetch_one(
    "UPDATE orphee_jobs SET file_state = %s, file_deleted_at = now(), file_deleted_reason = %s, pinned_at = NULL "
    "WHERE id = %s RETURNING id",
    (state, reason, job_id),
  )


async def touch_job_download(job_id: str) -> None:
  await fetch_one("UPDATE orphee_jobs SET last_downloaded_at = now() WHERE id = %s RETURNING id", (job_id,))


async def find_jobs_to_notify(ttl_days: float, notice_days: float) -> list[dict]:
  return await fetch_all(
    """
    SELECT j.id, j.user_id, j.title, j.finished_at, j.finished_at + make_interval(secs => %(ttl)s) AS expires_at
    FROM orphee_jobs j
    WHERE j.status = 'done' AND j.file_state = 'available' AND j.expiry_notice_sent_at IS NULL AND j.finished_at IS NOT NULL
      AND j.pinned_at IS NULL AND j.finished_at + make_interval(secs => %(ttl)s) < now() + make_interval(secs => %(notice)s)
    ORDER BY j.user_id, j.finished_at
    """,
    {"ttl": ttl_days * 86400, "notice": notice_days * 86400},
  )


async def claim_job_expiry_notice(job_id: str) -> bool:
  row = await fetch_one(
    "UPDATE orphee_jobs SET expiry_notice_sent_at = now() WHERE id = %s AND expiry_notice_sent_at IS NULL RETURNING id",
    (job_id,),
  )
  return row is not None


# ── Dossiers temporaires ─────────────────────────────────────────────────────

async def find_tmp_candidates(failed_ttl_hours: float, orphan_grace_hours: float, force_all_inactive: bool = False) -> list[tuple[str, str]]:
  """Dossiers de tmp/ supprimables : [(chemin, raison)].

  - tâche en cours (en file, prise, active) : JAMAIS (c'est ce que la reprise lit) ;
  - tâche réussie : déjà inutile ;
  - tâche en échec/annulée : gardé `failed_ttl_hours` après sa fin (reprise possible) ;
  - aucune tâche connue : orphelin, supprimé après `orphan_grace_hours` sans écriture.
  `force_all_inactive` (purge admin) : tout ce qui n'est pas en cours, sans délai."""
  root = paths.tmp_root()
  if not os.path.isdir(root):
    return []
  names = sorted(os.listdir(root))
  tasks = {
    str(r["id"]): r for r in await fetch_all(
      "SELECT id, status, coalesce(finished_at, updated_at) AS ended FROM orphee_tasks WHERE id::text = ANY(%s)", (names,),
    )
  }
  now = _now()
  candidates = []
  for name in names:
    path = os.path.join(root, name)
    task = tasks.get(name)
    if task is not None and task["status"] in ACTIVE_TASK_STATUSES:
      continue
    if task is None:
      modified = fsops.mtime(path)
      age_hours = (time.time() - modified) / 3600 if modified is not None else float("inf")
      if force_all_inactive or age_hours >= orphan_grace_hours:
        candidates.append((path, "dossier temporaire orphelin (aucune tâche)"))
    elif task["status"] in TERMINAL_FAILED_TASK_STATUSES:
      age_hours = (now - task["ended"]).total_seconds() / 3600
      if force_all_inactive or age_hours >= failed_ttl_hours:
        candidates.append((path, f"intermédiaires d'une tâche {task['status']} depuis {age_hours:.0f} h"))
    else:  # réussie
      candidates.append((path, "intermédiaires d'une tâche terminée"))
  return candidates


async def purge_tmp(candidates: list[tuple[str, str]], dry_run: bool = False) -> PurgeResult:
  result = PurgeResult(dry_run)
  for path, reason in candidates:
    size = fsops.path_size(path)
    result.items.append(PurgeItem("tmp", os.path.basename(path), path, size, reason))
    if dry_run:
      continue
    try:
      fsops.delete_path(path, reason)
    except OSError as e:
      result.items.pop()
      result.failures.append(f"{path} : {e}")
  return result


# ── Orphelins : fichiers sans ligne en base ─────────────────────────────────

async def find_orphans(grace_hours: float, force: bool = False) -> list[tuple[str, str, str]]:
  """[(type, chemin, raison)] — dossiers de sources/ et renders/ sans ligne en
  base, sans écriture depuis `grace_hours`. `force` : sans délai (purge
  admin). Un dossier dont la ligne existe n'est jamais orphelin, même si elle
  dit « fichier supprimé » (cas rattrapé par la restauration / le prochain
  passage d'expiration, jamais par une suppression aveugle)."""
  found: list[tuple[str, str, str]] = []

  for kind, root, table, extra in (
    ("source", paths.sources_root(), "orphee_clipper_sources", ""),
    ("render", paths.renders_root(), "orphee_montage_renders", ""),
  ):
    if not os.path.isdir(root):
      continue
    names = sorted(os.listdir(root))
    known = {str(r["id"]) for r in await fetch_all(f"SELECT id FROM {table} WHERE id::text = ANY(%s){extra}", (names,))}
    for name in names:
      if name in known:
        continue
      path = os.path.join(root, name)
      modified = fsops.mtime(path)
      age_hours = (time.time() - modified) / 3600 if modified is not None else float("inf")
      if force or age_hours >= grace_hours:
        found.append((kind, path, f"fichiers orphelins (aucune ligne en base), inactifs depuis {age_hours:.0f} h"))
  return found


async def purge_orphans(orphans: list[tuple[str, str, str]], dry_run: bool = False) -> PurgeResult:
  result = PurgeResult(dry_run)
  for kind, path, reason in orphans:
    size = fsops.path_size(path)
    result.items.append(PurgeItem("orphan", os.path.basename(path), path, size, reason))
    if dry_run:
      continue
    try:
      fsops.delete_path(path, reason)
    except OSError as e:
      result.items.pop()
      result.failures.append(f"{path} : {e}")
  return result
