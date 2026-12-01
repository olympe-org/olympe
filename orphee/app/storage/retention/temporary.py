"""Working folders of tasks, and files that no database row owns."""
import os
import time
from ...pg import fetch_all
from .. import fsops, paths
from .common import ACTIVE_TASK_STATUSES, PurgeItem, PurgeResult, TERMINAL_FAILED_TASK_STATUSES, _now


async def find_tmp_candidates(failed_ttl_hours: float, orphan_grace_hours: float, force_all_inactive: bool = False) -> list[tuple[str, str]]:
  """Deletable folders of tmp/: [(path, reason)].

  - active task (queued, leased, running): NEVER, a resume reads it;
  - successful task: already useless;
  - failed or cancelled task: kept `failed_ttl_hours` after its end;
  - unknown task: orphan, deleted after `orphan_grace_hours` without writes.
  `force_all_inactive` (admin purge): everything inactive, without delay."""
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
    else:  # succeeded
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


async def find_orphans(grace_hours: float, force: bool = False) -> list[tuple[str, str, str]]:
  """[(kind, path, reason)] for folders of sources/ and renders/ without a row and untouched for
  `grace_hours` (`force`: without delay, for admin purges). A folder whose row exists is never an
  orphan, even if the row says the file is deleted."""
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
