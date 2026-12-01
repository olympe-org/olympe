"""File operations: sizes, disk space and LOGGED deletion. Every deletion goes through `delete_path`,
never a stray `shutil.rmtree`."""
import os
import shutil
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

# single logging entry point, replaced by the tests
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
  """Space of the disk holding the storage. shutil.disk_usage rather than statvfs: `used` is
  total - free."""
  from . import paths
  target = path or paths.base()
  usage = shutil.disk_usage(target if os.path.exists(target) else os.path.dirname(target) or "/")
  return DiskUsage(total=usage.total, used=usage.total - usage.free, free=usage.free)


def iter_files(path: str) -> Iterator[str]:
  """Regular files under `path` (or the file itself)."""
  if os.path.isfile(path):
    yield path
    return
  for root, _dirs, files in os.walk(path):
    for name in files:
      yield os.path.join(root, name)


def path_size(path: str) -> int:
  """Size in bytes of a file or folder, 0 if missing. Symlinks are not followed."""
  total = 0
  for file_path in iter_files(path):
    try:
      if not os.path.islink(file_path):
        total += os.path.getsize(file_path)
    except OSError:
      continue  # the file disappeared between listing and measuring
  return total


def delete_path(path: str, reason: str) -> int:
  """Deletes a file or folder and returns the bytes freed (0 if missing), logging path, size and
  reason. Raises OSError if it still exists afterwards: the caller must then NOT mark the row as
  deleted."""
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
  """Like `delete_path` without raising, for best effort cleanups. Returns 0 on failure."""
  try:
    return delete_path(path, reason)
  except OSError as e:
    _log(f"[storage] échec de suppression {path} — {reason} : {e}")
    return 0


def ensure_dir(path: str) -> str:
  os.makedirs(path, exist_ok=True)
  return path


def mtime(path: str) -> Optional[float]:
  """Latest modification of a folder or its direct content, to tell whether it is abandoned."""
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
