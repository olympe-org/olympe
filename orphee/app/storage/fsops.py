"""Opérations sur les fichiers : tailles, espace disque, suppression
JOURNALISÉE. Toute suppression passe par `delete_path` (chemin, taille,
raison dans le journal) — jamais de `shutil.rmtree` éparpillé."""
import os
import shutil
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

# Un seul point d'entrée pour le journal : les tests le remplacent.
_log: Callable[[str], None] = print


@dataclass(frozen=True)
class DiskUsage:
  total: int
  used: int
  free: int

  @property
  def used_percent(self) -> float:
    return 100.0 * self.used / self.total if self.total else 0.0


def disk_usage(path: Optional[str] = None) -> DiskUsage:
  """Espace du disque qui porte le stockage. `shutil.disk_usage` plutôt que
  `statvfs` brut : `used` = total - free (réservé root exclu de `free`)."""
  from . import paths
  target = path or paths.base()
  usage = shutil.disk_usage(target if os.path.exists(target) else os.path.dirname(target) or "/")
  return DiskUsage(total=usage.total, used=usage.total - usage.free, free=usage.free)


def iter_files(path: str) -> Iterator[str]:
  """Fichiers réguliers sous `path` (le fichier lui-même s'il en est un)."""
  if os.path.isfile(path):
    yield path
    return
  for root, _dirs, files in os.walk(path):
    for name in files:
      yield os.path.join(root, name)


def path_size(path: str) -> int:
  """Taille en octets d'un fichier ou d'un dossier ; 0 si absent. Les liens
  symboliques ne sont pas suivis (jamais compter deux fois)."""
  total = 0
  for file_path in iter_files(path):
    try:
      if not os.path.islink(file_path):
        total += os.path.getsize(file_path)
    except OSError:
      continue  # fichier disparu entre le parcours et la mesure
  return total


def delete_path(path: str, reason: str) -> int:
  """Supprime un fichier ou un dossier ; retourne les octets libérés (0 si
  absent). Journalise (chemin, taille, raison). Lève OSError si l'élément est
  toujours là après la tentative : l'appelant ne doit alors PAS marquer la
  ligne en base comme supprimée (même garde que l'ancien purge_source_dir)."""
  if not os.path.lexists(path):
    return 0
  size = path_size(path)
  if os.path.isdir(path) and not os.path.islink(path):
    shutil.rmtree(path, ignore_errors=True)
  else:
    try:
      os.remove(path)
    except FileNotFoundError:
      pass
    except OSError:
      pass
  if os.path.lexists(path):
    raise OSError(f"Suppression incomplète : {path}")
  _log(f"[storage] supprimé {path} ({size} octets) — {reason}")
  return size


def delete_quietly(path: str, reason: str) -> int:
  """Comme `delete_path`, sans lever : pour les nettoyages best-effort
  (dossier de travail d'un job annulé…). Retourne 0 si la suppression échoue."""
  try:
    return delete_path(path, reason)
  except OSError as e:
    _log(f"[storage] échec de suppression {path} — {reason} : {e}")
    return 0


def ensure_dir(path: str) -> str:
  os.makedirs(path, exist_ok=True)
  return path


def mtime(path: str) -> Optional[float]:
  """Date de dernière modification (la plus récente d'un dossier et de son
  contenu direct) — sert à juger qu'un dossier est abandonné."""
  try:
    latest = os.path.getmtime(path)
  except OSError:
    return None
  if os.path.isdir(path):
    for name in os.listdir(path):
      try:
        latest = max(latest, os.path.getmtime(os.path.join(path, name)))
      except OSError:
        continue
  return latest
