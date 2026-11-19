"""Logs persistants (brief phase A, résistance, suite, 2026-11-18) : `docker
logs` lit le pilote de log du conteneur, perdu à chaque rebuild/recreate
(incident réel — logs d'un test de 30 min disparus après un rebuild). Ce
module fait écrire stdout/stderr EN PLUS dans un fichier sur
orphee-storage (volume partagé orphee/orphee-worker, survit à un
rebuild/restart), avec rotation à taille fixe pour ne jamais remplir le
disque — zéro changement requis sur les print() existants, partout dans
l'app.

install() doit être appelée UNE fois, au tout début du process (avant tout
print()) — voir worker.py et main.py."""
import os
import sys
import threading

from .config import APP_LOG_BACKUP_COUNT, APP_LOG_DIR, APP_LOG_MAX_BYTES


class _RotatingFileSink:
  """Partagé entre le tee stdout ET le tee stderr (un seul fichier, un seul
  verrou) — plusieurs threads écrivent en pratique (ex. le thread de
  heartbeat de task_queue.py), jamais sûr sans verrou explicite."""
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
  """Écrit vers le flux d'origine (toujours — `docker logs` continue de
  fonctionner pour un suivi en direct) ET vers le fichier persistant."""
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
    # isatty()/fileno()/etc. — délégués au flux d'origine, jamais interceptés.
    return getattr(self._original, name)


def install(role: str) -> None:
  """role : 'api' ou 'worker' — un fichier distinct par rôle, même volume.
  N'échoue jamais bruyamment : si le volume n'est pas accessible pour une
  raison quelconque, on log un avertissement et on continue sans logs
  persistants plutôt que de bloquer le démarrage du service pour ça."""
  try:
    os.makedirs(APP_LOG_DIR, exist_ok=True)
    sink = _RotatingFileSink(os.path.join(APP_LOG_DIR, f"{role}.log"), APP_LOG_MAX_BYTES, APP_LOG_BACKUP_COUNT)
    sys.stdout = _Tee(sys.stdout, sink)
    sys.stderr = _Tee(sys.stderr, sink)
  except OSError as e:
    print(f"[log_setup] logs persistants désactivés ({APP_LOG_DIR} inaccessible) : {e}")
