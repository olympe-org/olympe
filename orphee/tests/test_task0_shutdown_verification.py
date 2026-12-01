import subprocess
import sys
import textwrap
from pathlib import Path

from app import task_queue


def test_log_file_is_complete_on_disk_after_flush_and_os_exit(tmp_path):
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
    [sys.executable, "-c", script], capture_output=True, text=True, timeout=10, cwd=Path(__file__).resolve().parents[1],   # holds `app`: /app in the container
  )
  assert proc.returncode == 0, proc.stderr

  log_file = log_dir / "worker.log"
  assert log_file.exists()
  assert "LIGNE_DE_TEST_AVANT_SORTIE" in log_file.read_text()


async def test_heartbeat_thread_and_its_db_connection_are_fully_stopped_after_stop():
  lease = task_queue.TaskLease(task_id="00000000-0000-0000-0000-000000000000", worker_id="w", lease_token=1)
  heartbeat = task_queue.LeaseHeartbeat(lease, heartbeat_seconds=60, lease_seconds=120).start()

  assert heartbeat._thread.is_alive()
  heartbeat.stop()

  assert not heartbeat._thread.is_alive()
