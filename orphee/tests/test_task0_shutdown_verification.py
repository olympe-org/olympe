"""Tâche 0 (vérification) : les logs doivent être réellement sur disque
avant os._exit(0) (qui ne vide aucun buffer Python), et aucune connexion DB
ne doit rester ouverte/orpheline après un arrêt (le thread de heartbeat est
le seul à en tenir une, hors des appels ponctuels déjà fermés par `async
with`)."""
import subprocess
import sys
import textwrap

from app import task_queue


def test_log_file_is_complete_on_disk_after_flush_and_os_exit(tmp_path):
  """Reproduit exactement la séquence de sortie de worker.py : print(),
  puis sys.stdout.flush(), puis os._exit(0) — le fichier de log doit
  contenir la ligne écrite, lue depuis un AUTRE process (donc bien sur
  disque, pas seulement dans un tampon Python du process mort)."""
  log_dir = tmp_path / "logs"
  script = textwrap.dedent(f"""
    import os, sys
    os.environ["APP_LOG_DIR"] = {str(log_dir)!r}
    from app import log_setup
    log_setup.install("worker")
    print("LIGNE_DE_TEST_AVANT_SORTIE")
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
  """)
  proc = subprocess.run(
    [sys.executable, "-c", script], capture_output=True, text=True, timeout=10, cwd="/app",
  )
  assert proc.returncode == 0, proc.stderr

  log_file = log_dir / "worker.log"
  assert log_file.exists()
  assert "LIGNE_DE_TEST_AVANT_SORTIE" in log_file.read_text()


async def test_heartbeat_thread_and_its_db_connection_are_fully_stopped_after_stop():
  """stop() doit joindre le thread (pas seulement poser un drapeau) — une
  fois stop() revenu, le thread (et la connexion DB synchrone qu'il ouvre à
  chaque battement) ne doit plus être actif, pour qu'aucune connexion ne
  reste orpheline après l'arrêt d'une tâche."""
  lease = task_queue.TaskLease(task_id="00000000-0000-0000-0000-000000000000", worker_id="w", lease_token=1)
  heartbeat = task_queue.LeaseHeartbeat(lease, heartbeat_seconds=60, lease_seconds=120).start()

  assert heartbeat._thread.is_alive()
  heartbeat.stop()

  assert not heartbeat._thread.is_alive()
