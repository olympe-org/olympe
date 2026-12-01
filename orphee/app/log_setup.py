"""Persistent logs: `docker logs` is lost when a container is recreated, so stdout and stderr are also
written to a rotating file on the shared storage volume, without changing any print().

Call install() once, before any print() (see worker.py and main.py)."""
import os
import sys
import threading

from .config import APP_LOG_BACKUP_COUNT, APP_LOG_DIR, APP_LOG_MAX_BYTES


class _RotatingFileSink:
  """Shared by the stdout and stderr tees (one file, one lock): several threads write."""
  def __init__(self, path: str, max_bytes: int, backup_count: int):
    self._path = path
    self._max_bytes = max_bytes
    self._backup_count = backup_count
    self._lock = threading.Lock()
    self._file = open(path, "a", buffering=1)

  def write(self, data: str) -> None:
    with self._lock:
      try:
        self._file.write(data)
        if self._file.tell() >= self._max_bytes:
          self._rotate()
      except OSError:
        pass

  def _rotate(self) -> None:
    self._file.close()
    for i in range(self._backup_count - 1, 0, -1):
      src, dst = f"{self._path}.{i}", f"{self._path}.{i + 1}"
      if os.path.exists(src):
        os.replace(src, dst)
    if os.path.exists(self._path):
      os.replace(self._path, f"{self._path}.1")
    self._file = open(self._path, "a", buffering=1)

  def flush(self) -> None:
    with self._lock:
      try:
        self._file.flush()
      except OSError:
        pass


class _Tee:
  """Writes to the original stream (so `docker logs` still works) and to the file."""
  def __init__(self, original, sink: _RotatingFileSink):
    self._original = original
    self._sink = sink

  def write(self, data: str) -> int:
    self._original.write(data)
    self._sink.write(data)
    return len(data)

  def flush(self) -> None:
    self._original.flush()
    self._sink.flush()

  def __getattr__(self, name):
    # isatty(), fileno() and the rest go to the original stream
    return getattr(self._original, name)


def install(role: str) -> None:
  """role: 'api' or 'worker', one file each. Never blocks startup: if the volume is unavailable it only
  warns and continues without persistent logs."""
  try:
    os.makedirs(APP_LOG_DIR, exist_ok=True)
    sink = _RotatingFileSink(os.path.join(APP_LOG_DIR, f"{role}.log"), APP_LOG_MAX_BYTES, APP_LOG_BACKUP_COUNT)
    sys.stdout = _Tee(sys.stdout, sink)
    sys.stderr = _Tee(sys.stderr, sink)
  except OSError as e:
    print(f"[log_setup] logs persistants désactivés ({APP_LOG_DIR} inaccessible) : {e}")
